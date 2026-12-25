"""零依赖自检：必备文件、语法、双链完整性、密钥扫描、本机路径残留。

用法：python selftest.py
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ok = True


def check(cond, msg):
    global ok
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        ok = False


required = [
    ".gitignore", "README.md", "SCHEMA.md", "SECURITY.md",
    "config.example.env", "requirements.txt",
    "ingest.py", "retriever.py", "bot.py", "build_index.py",
    "wikiutil.py", "llmconf.py", "tests/acceptance_test.py",
    "wiki/index.md",
]
for f in required:
    check((ROOT / f).exists(), f"存在 {f}")

# README 引用的截图必须全部存在
readme = (ROOT / "README.md").read_text(encoding="utf-8")
imgs = sorted(set(re.findall(r"!\[[^\]]*\]\((docs/screenshots/[^)]+)\)", readme)))
for img in imgs:
    check((ROOT / img).is_file(), f"存在截图 {img}")

for py in list(ROOT.glob("*.py")) + list((ROOT / "tests").glob("*.py")):
    try:
        ast.parse(py.read_text(encoding="utf-8"))
        check(True, f"语法 {py.relative_to(ROOT).as_posix()}")
    except SyntaxError as e:
        check(False, f"语法 {py.name}: {e}")

# 双链完整性
index = (ROOT / "wiki/index.md").read_text(encoding="utf-8")
links = re.findall(r"\[\[([^\]#]+)#", index)
pages = {p.name for p in (ROOT / "wiki").glob("*.md")}
broken = sorted({p for p in links if p not in pages})
check(len(links) > 0 and not broken, f"双链 {len(links)} 条, 断链 {broken}")

# 密钥与本机路径扫描
pats = [re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
        re.compile(r"[0-9a-fA-F]{32}\.[A-Za-z0-9_-]+"),
        re.compile(r"cli_[A-Za-z0-9]{10,}")]
privacy = [re.compile(r"\u738b\u751f"), re.compile(r"[A-Za-z]:\\Users\\")]
hits, leaks = [], []
for p in ROOT.rglob("*"):
    if p.is_file():
        try:
            t = p.read_text(encoding="utf-8")
        except Exception:
            continue
        for pat in pats:
            if pat.search(t):
                hits.append(str(p.relative_to(ROOT)))
        for pat in privacy:
            if pat.search(t):
                leaks.append(str(p.relative_to(ROOT)))
check(not hits, f"密钥扫描命中 {sorted(set(hits))}")
check(not leaks, f"本机路径残留 {sorted(set(leaks))}")

print("=== RESULT:", "ALL PASS" if ok else "FAILED", "===")
sys.exit(0 if ok else 1)
