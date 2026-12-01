"""S5-04切分离线检查；不读配置、Key或会话，不请求模型。

S5-03报告的指纹属于验收快照。此处复验旧检索结果与计数，不改历史指纹。
"""
import ast
from copy import deepcopy
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parent.parent
SOURCE = PROJECT / "stage5_retrieval.py"
ENV = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}


def require(value, message):
    if not value:
        raise AssertionError(message)


def row(text="ABCDEFGHIJ", identifier="doc-a"):
    return {"id": identifier, "title": "临时切分资料", "text": text,
            "source_url": "https://example.org/fixture/" + identifier}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    before = SOURCE.read_bytes()
    data_before = (PROJECT / "knowledge_sources.json").read_bytes()
    stamp = hashlib.sha256(before).hexdigest()[:8]
    cached, results = {}, []

    def forbidden(*args, **kwargs):
        raise AssertionError("切分函数只处理内存资料，不读写文件、配置或访问网络")

    @contextlib.contextmanager
    def isolated():
        with patch("builtins.open", side_effect=forbidden), \
                patch("io.open", side_effect=forbidden), \
                patch("builtins.input", side_effect=forbidden), \
                patch("socket.socket.connect", side_effect=forbidden), \
                patch("socket.create_connection", side_effect=forbidden):
            yield

    def candidate():
        if "module" not in cached:
            tree = ast.parse(before)
            allowed = {"argparse", "json", "pathlib", "sys", "urllib.parse"}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    require(all(a.name in allowed for a in node.names), "本课不新增SDK或配置依赖")
                if isinstance(node, ast.ImportFrom):
                    require(node.level == 0 and node.module in allowed, "本课保留标准库独立入口")
            module = load(SOURCE, "s504_candidate")
            require(callable(getattr(module, "chunk_documents", None)), "保留chunk_documents入口")
            cached["module"] = module
        return cached["module"]

    def call(documents, *args):
        fn = candidate().chunk_documents
        output = io.StringIO()
        with isolated(), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            chunks = fn(documents, *args)
        require(not output.getvalue(), "只返回片段，展示交给CLI")
        return chunks

    def spans(chunks):
        require(isinstance(chunks, list), "返回list")
        return [(c["start"], c["end"], c["text"]) for c in chunks]

    def simple():
        require(spans(call([row()], 4, 1)) == [(0, 4, "ABCD"), (3, 7, "DEFG"), (6, 10, "GHIJ")],
                "窗口4、重叠1应为[0:4]、[3:7]、[6:10]，到末尾立即停止")

    def edges():
        for text in ("A", "ABCD"):
            require(spans(call([row(text)], 4, 1)) == [(0, len(text), text)], "短文或恰好一个窗口只返回一片")
        require(spans(call([row("ABCDE")], 4, 0)) == [(0, 4, "ABCD"), (4, 5, "E")], "无重叠尾片不得丢失")
        require(spans(call([row("ABCDE")], 4, 3)) == [(0, 4, "ABCD"), (1, 5, "BCDE")], "最大合法重叠仍前进，不生成多余重复尾片")

    def unicode():
        text = "甲😀 \n乙丙丁"
        require(spans(call([row(text)], 4, 1)) == [(0, 4, "甲😀 \n"), (3, 7, "\n乙丙丁")],
                "按Python字符位置切片，保留空白／换行；不能按UTF-8字节切或strip")

    def validation():
        for size, overlap, error in [(True, 0, TypeError), (4, False, TypeError),
                (1.5, 0, TypeError), (4, "1", TypeError), (None, 0, TypeError),
                (0, 0, ValueError), (-1, 0, ValueError), (4, -1, ValueError),
                (4, 4, ValueError), (4, 5, ValueError)]:
            try:
                call([], size, overlap)
            except error:
                continue
            raise AssertionError(f"空资料也先校验size={size!r}, overlap={overlap!r}并抛{error.__name__}")

    def metadata():
        docs = [row(), row("甲乙", "doc-b")]
        original = deepcopy(docs)
        chunks = call(docs, 4, 1)
        require(len(chunks) == 4, "每条资料独立切分，不跨文档拼接")
        for c, doc, i in zip(chunks, [docs[0]] * 3 + [docs[1]], [0, 1, 2, 0]):
            require(set(c) == {"id", "document_id", "title", "text", "source_url", "start", "end"}, "七字段需完整且无额外字段")
            require(c["id"] == f'{doc["id"]}::chunk:{i}' and c["document_id"] == doc["id"], "片段ID包含原ID与从0开始序号，保留document_id")
            require(c["title"] == doc["title"] and c["source_url"] == doc["source_url"], "标题与来源原样保留")
            require(type(c["start"]) is int and type(c["end"]) is int, "位置是整数")
            require(c["text"] == doc["text"][c["start"]:c["end"]], "位置须能还原片段，不改写文本")
            require(all(c is not d for d in docs), "返回新字典")
        require(docs == original, "不修改原资料")
        chunks[0]["text"] = "调用方改动"
        require(docs == original, "返回值修改不影响原资料")

    def defaults():
        require(call([]) == [], "合法空资料返回[]")
        require(spans(call([row("甲" * 150)])) == [(0, 120, "甲" * 120), (100, 150, "甲" * 50)], "默认窗口120、重叠20")

    def cli():
        with tempfile.TemporaryDirectory(prefix="geo-history-s504-cli-") as tmp:
            directory = Path(tmp)
            entry = directory / SOURCE.name
            entry.write_bytes(before)
            (directory / "knowledge_sources.json").write_text(json.dumps([row()], ensure_ascii=False), encoding="utf-8")
            def run(*args):
                return subprocess.run([sys.executable, "-B", str(entry), *args], cwd=directory,
                    env=ENV, capture_output=True, text=True, timeout=15)
            ok = run("--show-chunks", "--chunk-size", "4", "--overlap", "1")
            require(ok.returncode == 0 and not ok.stderr and spans(json.loads(ok.stdout)) == [(0, 4, "ABCD"), (3, 7, "DEFG"), (6, 10, "GHIJ")], "CLI切分预览输出JSON并退出0")
            bad = run("--show-chunks", "--chunk-size", "0")
            require(bad.returncode == 1 and not bad.stdout and "资料切分失败" in bad.stderr, "CLI非法参数明确退出1")

    def regression():
        r = subprocess.run([sys.executable, "-B", str(PROJECT / "test/check_s5_02.py")], cwd=PROJECT,
            env=ENV, capture_output=True, text=True, timeout=600)
        require(r.returncode == 0 and "12/12 项通过" in r.stdout, "旧检索／加载及此前整链须保持：" + (r.stdout + r.stderr)[-1200:])
        # 历史测量指纹绑定旧源码，不为新增切分占位而改写已验收报告。
        old = load(PROJECT / "test/check_s5_03.py", "s504_old_eval")
        measured = old.measure_fixed_queries(old.snapshot())
        report = (PROJECT / "STAGE5_RETRIEVAL_REVIEW.md").read_text(encoding="utf-8")
        old.validate_table(report, measured)
        old.validate_conclusions(report)

    for title, action in [("窗口与重叠", simple), ("短文、整窗与尾片边界", edges),
            ("中文、emoji与空白原样切片", unicode), ("类型／范围与空集校验", validation),
            ("来源、位置、ID及输入隔离", metadata), ("默认参数与空资料", defaults),
            ("CLI预览与错误退出码", cli), ("旧12项及S5-03检索结果／报告计数", regression)]:
        try:
            action()
        except Exception as error:
            results.append(False)
            print(f"未通过｜{title}：{type(error).__name__}: {error}")
        else:
            results.append(True)
            print(f"通过  ｜{title}")
    unchanged = SOURCE.read_bytes() == before and (PROJECT / "knowledge_sources.json").read_bytes() == data_before
    print(f"\n{sum(results)}/{len(results)} 项通过；入口源码 {stamp}。")
    print("仅验证字符切分与来源位置契约，不证明token限制、语义完整或检索质量提升；未请求模型。")
    if not unchanged:
        print("检查期间源码或资料变化，请重跑。")
    return 0 if all(results) and unchanged else 1


if __name__ == "__main__":
    raise SystemExit(main())
