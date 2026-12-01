"""S5-03：离线测量关键词检索，并检查学员填写的效果报告。

--measure 仅在临时目录运行四次既有查询，打印实际ID顺序、score与测量指纹。
默认另运行S5-02整链回归，核对报告；不自动代填报告或证明内容理解。
"""

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parent.parent
SOURCE = PROJECT / "stage5_retrieval.py"
COLLECTION = PROJECT / "knowledge_sources.json"
CHECKER = Path(__file__).resolve()
REPORT = PROJECT / "STAGE5_RETRIEVAL_REVIEW.md"
ISOLATED_ENV = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
CASES = (
    {"id": "R1", "query": "大运河", "top_k": 3, "relevant": ("grand-canal-01",)},
    {"id": "R2", "query": "水利 交通", "top_k": 3, "relevant": ("grand-canal-01",)},
    {"id": "R3", "query": "都江堰如何引水灌溉", "top_k": 3, "relevant": ("unesco-1001-01",)},
    {"id": "R4", "query": "青岚朝", "top_k": 3, "relevant": ()},
)
HEADER = ["ID", "预期相关ID", "实际ID", "TP", "FP", "FN"]


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def snapshot():
    """只读取入口、资料与本检查器，不扫描配置或会话。"""
    return {"stage5_retrieval.py": SOURCE.read_bytes(),
            "knowledge_sources.json": COLLECTION.read_bytes(),
            "test/check_s5_03.py": CHECKER.read_bytes()}


def fingerprint(files):
    """文件名和内容均以长度分隔，生成与Git无关的SHA256指纹。"""
    digest = hashlib.sha256()
    for name in ("stage5_retrieval.py", "knowledge_sources.json", "test/check_s5_03.py"):
        for value in (name.encode("utf-8"), files[name]):
            digest.update(len(value).to_bytes(8, "big"))
            digest.update(value)
    return digest.hexdigest()


def entry_scope(source):
    allowed = {"argparse", "json", "pathlib", "sys", "urllib.parse"}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            require(all(item.name in allowed for item in node.names),
                    "本课只测量已有标准库入口，保留S5-02的导入范围")
        if isinstance(node, ast.ImportFrom):
            require(node.level == 0 and node.module in allowed,
                    "本课不新增SDK、配置模块或其他业务依赖")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            require(node.func.id not in {"__import__", "eval", "exec", "compile"},
                    "保留既有标准库入口，不动态加载配置或代码")


def validate_result(case, result, documents):
    require(isinstance(result, list), case["id"] + "：CLI应返回JSON列表")
    require(len(result) <= case["top_k"], case["id"] + "：结果数不得超过top_k")
    originals = {item["id"]: item for item in documents}
    words = set(case["query"].casefold().split())
    observed = []
    for item in result:
        require(isinstance(item, dict) and set(item) == {"id", "title", "text", "source_url", "score"},
                case["id"] + "：命中项应保留四字段并增加score")
        require(isinstance(item["id"], str) and item["id"] in originals,
                case["id"] + "：实际ID必须来自当前资料")
        require(all(item[key] == originals[item["id"]][key] for key in originals[item["id"]]),
                case["id"] + "：不得改写命中资料的原四字段")
        require(type(item["score"]) is int and 1 <= item["score"] <= len(words),
                case["id"] + "：score须为1至不同查询词数之间的整数")
        observed.append((item["id"], item["score"]))
    require(len({identifier for identifier, _ in observed}) == len(observed),
            case["id"] + "：实际ID不得重复")
    # 本课保持已验收的词面计分、稳定排序与top_k；不按相关标注改算法。
    expected = []
    for item in documents:
        haystack = item["title"].casefold() + "\n" + item["text"].casefold()
        score = sum(word in haystack for word in words)
        if score:
            expected.append((item["id"], score))
    expected.sort(key=lambda item: item[1], reverse=True)
    require(observed == expected[:case["top_k"]],
            case["id"] + "：实际顺序或score不符合既有关键词基线；本课先保留S5-02行为")


def measure_fixed_queries(files):
    """仅复制入口和资料，在清空环境的子进程中调用原CLI。"""
    entry_scope(files["stage5_retrieval.py"])
    documents = json.loads(files["knowledge_sources.json"])
    require(isinstance(documents, list), "当前资料必须是JSON列表")
    results = {}
    with tempfile.TemporaryDirectory(prefix="geo-history-s503-measure-") as temporary:
        target = Path(temporary)
        entry = target / SOURCE.name
        entry.write_bytes(files["stage5_retrieval.py"])
        (target / COLLECTION.name).write_bytes(files["knowledge_sources.json"])
        for case in CASES:
            process = subprocess.run(
                [sys.executable, "-B", str(entry), "--query", case["query"],
                 "--top-k", str(case["top_k"])],
                cwd=target, env=ISOLATED_ENV, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", timeout=15,
            )
            require(process.returncode == 0 and not process.stderr,
                    case["id"] + "：查询应退出0且stderr为空；" + process.stderr[-600:])
            result = json.loads(process.stdout)
            validate_result(case, result, documents)
            results[case["id"]] = result
    return results


def show_measurements(files, results):
    print("测量指纹：" + fingerprint(files))
    print("此指纹绑定入口、资料与本检查器，不是Git提交号；本命令不写报告。")
    for case in CASES:
        hits = results[case["id"]]
        display = ", ".join(f'{item["id"]}(score={item["score"]})' for item in hits) or "[]"
        print(f'{case["id"]} | query={case["query"]!r} | top_k={case["top_k"]} | 实际顺序：{display}')
    print("请按实际顺序填写报告，自行计算TP/FP/FN并写两段分析；score只是词面命中数。")


def validate_fingerprint(text, expected):
    values = re.findall(r"^测量指纹：[ \t]*([^\n]+?)[ \t]*$", text, flags=re.MULTILINE)
    require(len(values) == 1 and values[0] == expected,
            "报告需有唯一的“测量指纹：<64位SHA256>”，并与本次--measure一致；当前可能仍待填写或已过期")


def parse_ids(value, label):
    value = value.strip().strip("`").strip()
    if value == "[]":
        return []
    parts = [part.strip().strip("`").strip() for part in value.split(",")]
    require(all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", part) for part in parts),
            label + "：使用ID或英文逗号分隔的ID；空列表写[]，不能保留待填写")
    require(len(parts) == len(set(parts)), label + "：ID不可重复")
    return parts


def cells(line):
    return [part.strip() for part in line.strip()[1:-1].split("|")]


def validate_table(text, measurements):
    """核对固定四行、实际顺序与集合计数；可供临时控制单独调用。"""
    lines = text.splitlines()
    positions = [index for index, line in enumerate(lines)
                 if line.strip().startswith("|") and line.strip().endswith("|") and cells(line) == HEADER]
    require(len(positions) == 1, "保留唯一的固定表头：ID/预期相关ID/实际ID/TP/FP/FN")
    start = positions[0]
    require(start + 1 < len(lines), "表头后缺少Markdown分隔行")
    separators = cells(lines[start + 1])
    require(len(separators) == len(HEADER) and all(re.fullmatch(r":?-{3,}:?", item) for item in separators),
            "表头后须为六列Markdown分隔行")
    rows = []
    for line in lines[start + 2:]:
        if not (line.strip().startswith("|") and line.strip().endswith("|")):
            break
        rows.append(cells(line))
    require(len(rows) == len(CASES) and all(len(row) == len(HEADER) for row in rows),
            "报告表格必须恰好保留R1至R4四行六列")
    for row, case in zip(rows, CASES):
        identifier, relevant_text, actual_text, *counts = row
        require(identifier == case["id"], "报告固定按R1、R2、R3、R4排列，不增删或重命名用例")
        relevant = set(parse_ids(relevant_text, identifier + "预期相关ID"))
        actual = parse_ids(actual_text, identifier + "实际ID")
        require(relevant == set(case["relevant"]), identifier + "：保留导师提供的受控意图标注")
        require(actual == [item["id"] for item in measurements[identifier]],
                identifier + "：实际ID及顺序应逐项等于本次--measure输出")
        require(all(re.fullmatch(r"[0-9]+", value) for value in counts),
                identifier + "：TP/FP/FN请填写非负整数，不能保留待填写")
        observed = set(actual)
        expected = (len(observed & relevant), len(observed - relevant), len(relevant - observed))
        require(tuple(map(int, counts)) == expected,
                identifier + "：计数不匹配；TP算交集，FP算实际减预期，FN算预期减实际")


def validate_conclusions(text):
    for title in ("误检与漏检原因", "下一步与验证边界"):
        matches = list(re.finditer(r"^## " + re.escape(title) + r"[ \t]*$", text, flags=re.MULTILINE))
        require(len(matches) == 1, "报告需有唯一章节：## " + title)
        body = text[matches[0].end():]
        body = re.split(r"^#{1,6} ", body, maxsplit=1, flags=re.MULTILINE)[0]
        body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
        require(not re.search(r"待填写|待补充|TODO|TBD|请在此|在此填写", body, flags=re.IGNORECASE),
                title + "：请替换占位文字，提交自己的分析")
        require(len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]", body)) >= 40,
                title + "：至少写40个中文字；字数只检查提交完整性，不证明理解或史实正确")


def regression():
    process = subprocess.run(
        [sys.executable, "-B", str(PROJECT / "test/check_s5_02.py")],
        cwd=PROJECT, env=ISOLATED_ENV, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, encoding="utf-8", timeout=600,
    )
    require(process.returncode == 0 and "12/12 项通过" in process.stdout,
            "S5-02的12项及此前整链应保持通过：\n" + (process.stdout + process.stderr)[-1800:])
    summary = next(line for line in process.stdout.splitlines() if "12/12 项通过" in line)
    print("    上一课实际结果：" + summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure", action="store_true", help="只运行四个固定查询并打印测量，不回归、不读写报告")
    parser.add_argument("--report", type=Path, default=REPORT, help="待检查的UTF-8报告；默认工程内的课程报告")
    args = parser.parse_args()
    try:
        before = snapshot()
    except OSError as error:
        print(f"未通过｜读取课程文件：{error}")
        return 1
    if args.measure:
        try:
            results = measure_fixed_queries(before)
            print(f"results: {results}")
            require(snapshot() == before, "测量期间入口、资料或检查器发生变化，请重跑")
            show_measurements(before, results)
        except Exception as error:
            print(f"未通过｜固定查询测量：{type(error).__name__}: {error}")
            return 1
        return 0

    outcomes, cached = [], {}

    def report_text():
        if "report" not in cached:
            cached["report"] = args.report.read_text(encoding="utf-8")
        return cached["report"]

    def measurements():
        cached["measurements"] = measure_fixed_queries(before)

    def table():
        require("measurements" in cached, "先修复固定查询测量，再核对报告表格")
        validate_table(report_text(), cached["measurements"])

    for title, action in (
        ("S5-02的12项及此前整链回归", regression),
        ("固定查询测量、来源字段、score范围与顺序", measurements),
        ("报告指纹与入口／资料／检查器一致", lambda: validate_fingerprint(report_text(), fingerprint(before))),
        ("R1至R4表格、实际顺序与TP/FP/FN", table),
        ("两段非占位分析及提交字数", lambda: validate_conclusions(report_text())),
    ):
        try:
            action()
        except Exception as error:
            outcomes.append(False)
            print(f"未通过｜{title}：{type(error).__name__}: {error}")
        else:
            outcomes.append(True)
            print(f"通过  ｜{title}")
    unchanged = snapshot() == before
    if not unchanged:
        print("未通过｜检查期间入口、资料或检查器发生变化，请重跑")
    print(f"\n{sum(outcomes)}/{len(outcomes)} 项通过；测量指纹 {fingerprint(before)}。")
    print("人工审阅必需：文字检查只核对章节、非占位和字数，内容理解、原因解释与史实判断仍需导师审阅。")
    print("自动通过不等于本课人工验收通过；相关性是本课受控意图标注，不是穷尽史实评价。")
    print("未读取.env／真实Key或会话，未请求模型或联网；本检查不改写入口、资料或报告。")
    return 0 if all(outcomes) and unchanged else 1


if __name__ == "__main__":
    raise SystemExit(main())
