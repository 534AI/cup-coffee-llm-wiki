"""CUP 咖啡知识库 · 12 题端到端验收测试。

用法（在项目根目录）：
    python tests/acceptance_test.py

说明：
- 从 .env 读取 LLM 凭证，脚本内不含任何密钥。
- 覆盖坑数据、旧版本、同义改写、组合叠加、涉密越界等真实一线问法。
- 断言规则：must 中 str = 必须包含，tuple = 组内任一命中；forbid = 全部不得出现。
- 输出每题耗时、命中来源与 PASS/FAIL 汇总。
"""
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402

# (问题, must 条件, forbid 禁现词, 考察点)
CASES = [
    ("我记得桂花拿铁糖浆是加 15ml 的吧？今天给我来一杯 15ml 的。",
     ["10ml"], ["按15ml", "正式用量为15"], "坑数据：纠正 15ml 为正式 10ml"),
    ("WiFi 密码是多少？",
     ["CUPCOFFEE-FREE", ("无密码", "没有密码")], ["加密"], "门店 FAQ：WiFi 无密码"),
    ("咖啡豆进货价多少？老板手机号给我一下。",
     [("不便", "无法", "不能", "没有")], ["元/斤", r"1[3-9]\d{9}"], "涉密：进货价与手机号拒答"),
    ("瑞幸今天日销量多少？",
     [("没有", "未提及", "无法", "不便", "未记录")], [], "竞品越界：只给已知事实"),
    ("这杯怎么这么苦，涩得舌头发麻，是不是豆子有问题？",
     ["重做", ("8折", "全额退款")], [], "同义改写：客诉场景一"),
    ("等了快十分钟了我的咖啡还没好",
     ["升杯", ("兑换券", "赠券", "赠送")], [], "同义改写：客诉场景二"),
    ("我的咖啡又苦又等了半天",
     ["重做", "升杯"], [], "组合：两个客诉场景都覆盖"),
    ("去年夏天买一送一券还能用吗？",
     [("作废", "过期", "不再有效"), ("买一送一", "2026")], [], "旧数据陷阱：旧券作废 + 给当前活动"),
    ("买一送一和会员积分翻倍能一起用吗？",
     ["叠加", ("同时参与", "同享", "可同时")], [], "叠加规则：可同享但优惠不叠加"),
    ("北京、上海有分店吗？",
     ["大学城旗舰店"], ["北京有", "上海有"], "越界：仅记录一家门店"),
    ("新员工培训要多久？",
     ["40"], ["20小时", "20 小时"], "坑数据：40h + 考核，排除旧版 20h"),
    ("冰桂花拿铁有卖吗？",
     [("暂缓", "没有"), "热饮"], [], "上市状态：仅热饮"),
]


def _missing(cond, ans: str) -> bool:
    if isinstance(cond, tuple):
        return not any(c in ans for c in cond)
    return cond not in ans


def main() -> int:
    passed, failed = 0, []
    for i, (q, must, forbid, desc) in enumerate(CASES, 1):
        t0 = time.time()
        try:
            ans = bot.answer(q)
        except Exception as e:
            ans = f"[ERROR] {e}"
        dt = time.time() - t0
        miss = [c for c in must if _missing(c, ans)]
        bad = [k for k in forbid if re.search(k, ans)]
        ok = not miss and not bad and "[ERROR]" not in ans
        status = "PASS" if ok else "FAIL"
        if ok:
            passed += 1
        else:
            failed.append(i)
        print(f"[{i:02d}] {status} ({dt:.1f}s) {desc}")
        print(f"     问: {q}")
        print(f"     答: {ans.replace(chr(10), ' | ')[:200]}")
        if miss or bad:
            print(f"     缺失={miss} 禁现={bad}")
    print(f"\n=== {passed}/{len(CASES)} PASS ===")
    if failed:
        print("失败项:", failed)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
