"""English text files (_EN.mdi2, _EN.ddi2) for every bundled firmware that has none.

Every number, register and layout cell is copied from the CH file; only cells with Chinese text change.
English comes from MANUAL below, then from a bundled EN file with the identical Chinese cell (the joint-module
files first), then from driverlist_en.json beside this script (translated 2026-11-17, not reviewed by RD).
Outside the joint-module family a bundled pair is used only when its numbers are those of the Chinese cell:
some of RD's English cells describe another firmware.
Run from mit_hmi/:  .venv/bin/python scripts/gen_driverlist_en.py [--write]   (without --write: report only)
"""

import csv
import io
import json
import os
import re
import sys

sys.path.insert(0, "src")
from dexmart import driverlist  # noqa: E402
from dexmart.catalog import MIT_FILES  # noqa: E402

B = "src/dexmart/data/driverlist/"
CJK = re.compile(r"[一-鿿]")
PARAM = re.compile(r"\d\d-\d\d:")
NUM = re.compile(r"\d+(?:\.\d+)?")
WRITE = "--write" in sys.argv
EXTRA = json.load(open(os.path.join(os.path.dirname(__file__), "driverlist_en.json"), encoding="utf-8"))

ALARMS = (
    "Overcurrent, 2{s}Overload, 3{s}Hall, 4{s}Overvoltage, 5{s}Undervoltage, 6{s}Mos OT, 7{s}{start}, 8{s}EEP, "
    "9{s}RGN OT, 10{s}Motor OT, 12{s}Overspeed, {enc}14{s}PWR ON RUN, 15{s}EXT Error, 16=PowLoss(MotorNFault), "
    "20{s}Hall {seq}, 21{s}Command, 22{s}Parameter(EEP), 23=MIT_Mode Protection, Others{s}Reserved"
)
POS = "Position correction value = Position correction value H * 65536 + Position correction value L"
MANUAL = {  # Chinese cell (whitespace collapsed) -> English
    "M1: 主馬達Encoder齒輪常數": "M1: Main Motor Encoder Gear Constant",
    "一個完整週期時主馬達Encoder運轉圈數; 設定為0時效果 = 6": "Number of main motor Encoder turns in one complete cycle; when set to 0, effect = 6",
    "M1: 輔助 Encoder 齒輪常數": "M1: Auxiliary Encoder Gear Constant",
    "一個完整週期時輔助 Encoder 運轉圈數; 設定為0時效果 = 7": "Number of auxiliary Encoder turns in one complete cycle; when set to 0, effect = 7",
    "M1: 位置校正值H": "M1: Position Correction Value H",
    "M1: 位置校正值L": "M1: Position Correction Value L",
    "位置校正值H": "Position Correction Value H",
    "位置校正值L": "Position Correction Value L",
    "位置校正值 = 位置校正值H * 65536 + 位置校正值L, 位置 = Sensor絕對位置 - 位置校正值": POS
    + ", Position = Sensor absolute position - Position correction value",
    "M1: 減速比分子": "M1: Gear Ratio Numerator",
    "M1: 減速比分母": "M1: Gear Ratio Denominator",
    "M1: KT 常數": "M1: KT Constant",
    "0 = Default ( 10K@25度C ); 1 = 10K@25度C; 2 = 100K@25度C; 其他設定保留": "0 = Default ( 10K@25°C ); 1 = 10K@25°C; 2 = 100K@25°C; Other settings reserved",
    "0 = 正常, 1=過電流, 2=過載, 3=Hall, 4=過電壓, 5=低電壓, 6=Mos OT, 7=啟動不良, 8=EEP, 9=RGN OT, 10=Motor OT, 12=過速, 13=Encoder Error, 14=PWR ON RUN, 15=EXT Error, 16=PowLoss(MotorNFault), 20=Hall序列, 21=指令, 22=參數(EEP), 23=MIT_Mode保護, 其他=保留": "0 = Normal, 1="
    + ALARMS.format(s="=", start="Startup Failure", enc="13=Encoder Error, ", seq="Sequence"),
    "1= 過電流, 2= 過載, 3= Hall, 4= 過電壓, 5= 低電壓, 6= Mos OT, 7= 啟動不良, 8= EEP, 9= RGN OT, 10= Motor OT, 12= 過速, 14= PWR ON RUN, 15= EXT Error, 16=PowLoss(MotorNFault), 20= Hall序列, 21= 指令, 22= 參數(EEP), 23=MIT_Mode保護, 其他= 保留": "1= "
    + ALARMS.format(s="= ", start="Start failure", enc="", seq="sequence"),
    "FOC 角度差": "FOC Angle Difference",
    "馬達Encoder 校正值 計算結果": "Motor Encoder Calibration Value Calculation Result",
    "引數2": "Arg2",
    "引數3": "Arg3",
    "引數4": "Arg4",
    "引數5": "Arg5",
    "Bit Field 形式; Bit0, 1 = 馬達類型 ( 0 = 無刷, 1 = 有刷 ); Bit2, 3, 4 = Sensor類型 ( 0 = 預設Sensor, 1 = Hall, 3 = 多線型EncoderABZ, 5 = 多線型EncoderAB, 7 = OMS1特殊Encoder ); Bit 8 ~ 11: UVW Swap Mode: 0 = UVW, 1 = UWV, 2 = VUW, 3 = VWU, 4 = WUV, 5 = WVU; Bit12: Encoder AB Swap Mode: 0 = Not Swapped, 1 = Swapped; Bit13: Encoder Z Inversion Mode: 0 = Not Inverted, 1 = Inverted. 注1: 設定為有刷時, 控制模式只能使用Duty; 注2: Bit2,3,4只有Encoder機種有效。": "Bit Field format; Bit0, 1 = Motor type ( 0 = Brushless, 1 = Brushed ); Bit2, 3, 4 = Sensor type ( 0 = Default Sensor, 1 = Hall, 3 = Multi-line EncoderABZ, 5 = Multi-line EncoderAB, 7 = OMS1 special Encoder ); Bit 8 ~ 11: UVW Swap Mode: 0 = UVW, 1 = UWV, 2 = VUW, 3 = VWU, 4 = WUV, 5 = WVU; Bit12: Encoder AB Swap Mode: 0 = Not Swapped, 1 = Swapped; Bit13: Encoder Z Inversion Mode: 0 = Not Inverted, 1 = Inverted. Note 1: When set to brushed, the control mode can only be Duty; Note 2: Bit2, 3, 4 are effective only on Encoder models.",
    "X2 ( A0X ) 功能": "X2 (A0X) Function",
    "X3 ( A1X ) 功能": "X3 (A1X) Function",
    "X4 ( A2X ) 功能": "X4 (A2X) Function",
    "X5 ( Always ON Input ) 功能": "X5 (Always ON Input) Function",
    "X6 ( Always ON Input ) 功能": "X6 (Always ON Input) Function",
    "Bit Field 形式; 目前僅 Bit 8 ~ 11 有效, 0 = 由 FWEEP 決定, 其他 = 由此參數決定; Bit 8 ~ 11: UVW Swap Mode: 0 = UVW, 1 = UWV, 2 = VUW, 3 = VWU, 4 = WUV, 5 = WVU;": "Bit Field format; currently only Bit 8 ~ 11 are effective, 0 = decided by FWEEP, other = decided by this parameter; Bit 8 ~ 11: UVW Swap Mode: 0 = UVW, 1 = UWV, 2 = VUW, 3 = VWU, 4 = WUV, 5 = WVU;",
    "實體IO X0": "Physical IO X0",
    "實體IO X1": "Physical IO X1",
    "實體IO X2 ( A0X )": "Physical IO X2 (A0X)",
    "實體IO X3 ( A1X )": "Physical IO X3 (A1X)",
    "實體IO X4 ( A2X )": "Physical IO X4 (A2X)",
    "Bit Field, Bit 0 = 位置命令型式: 0 = Encoder形式, Position = ( index, pulse ), 1 = 組合形式, Position = ( position value x Encoder resolution ); Bit 1 = CS Mode ( 只對 位置命令型式 = 0 時有效 ): 0 : Index = uint16_t; 1 : Index = int16_t": "Bit Field, Bit 0 = Position command format: 0 = Encoder format, Position = ( index, pulse ), 1 = Combined format, Position = ( position value x Encoder resolution ); Bit 1 = CS Mode ( only effective when position command format = 0 ): 0: Index = uint16_t; 1: Index = int16_t",
    "此參數不等於65535時有效果. 效果取代參數01-01之設定": "Effective when this parameter is not 65535. It replaces the setting of parameter 01-01",
    "保留": "Reserved",
    "中文": "English",
}


def norm(s):
    return " ".join(s.split())


def load(path):
    text = open(path, "rb").read().decode("utf-8-sig")
    return text, list(csv.reader(io.StringIO(text, newline="")))


def dump(path, rows, like):
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    out = buf.getvalue()
    if not like.endswith("\r\n"):
        out = out[:-2]
    if WRITE:
        open(path, "wb").write(out.encode("utf-8"))


def stem(key):
    return "{}{}_V{:04d}_Note".format(*key)


def same_numbers(zh, en):
    return sorted(NUM.findall(zh)) == sorted(NUM.findall(en))


# translation memories, the joint-module EN files first
family = [stem(k) for k in sorted(MIT_FILES) if os.path.exists(B + stem(k) + "_EN.mdi2")]
others = sorted(
    f[: -len("_EN.mdi2")]
    for f in os.listdir(B)
    if f.endswith("_EN.mdi2") and f[: -len("_EN.mdi2")] not in family
)
pair, cell, source = {}, {}, {}
for s in family + others:
    c = {r[0]: r for r in load(B + s + "_CH.mdi2")[1] if r and PARAM.fullmatch(r[0])}
    e = {r[0]: r for r in load(B + s + "_EN.mdi2")[1] if r and PARAM.fullmatch(r[0])}
    for k in c:
        if k in e and not CJK.search(e[k][9] + e[k][10]):
            pair.setdefault((norm(c[k][9]), norm(c[k][10])), (e[k][9], e[k][10]))
            for j in (9, 10):
                if CJK.search(c[k][j]) and norm(c[k][j]) not in cell:
                    cell[norm(c[k][j])], source[norm(c[k][j])] = e[k][j], s
    if os.path.exists(B + s + "_EN.ddi2"):
        for a, b in zip(load(B + s + "_CH.ddi2")[1], load(B + s + "_EN.ddi2")[1]):
            if s not in family and (a[:1] != b[:1] or len(a) != len(b)):
                continue  # another family: only rows that are the same item in both files
            for x, y in zip(a, b):
                if CJK.search(x) and not CJK.search(y) and norm(x) not in cell:
                    cell[norm(x)], source[norm(x)] = y, s

missing, borrowed = {}, {}


def tr(x, where, strict=False):
    if not CJK.search(x):
        return x
    k = norm(x)
    if k in MANUAL:
        return MANUAL[k]
    if k in cell and not (strict and not same_numbers(k, cell[k])):
        if source[k] not in family and not strict:
            borrowed.setdefault(k, (cell[k], source[k], where))
        return cell[k]
    if strict and k in EXTRA:
        return EXTRA[k]
    missing.setdefault(k, where)
    return x


# every CH file set without English texts: {output stem: (mdi2 name, ddi2 name)}; file names vary, headers do not
driverlist.set_language("EN")
todo = {
    stem(k): (f.mdi2.name, f.ddi2.name if f.ddi2 else None)
    for k, f in sorted(driverlist.scan_files().files.items())
    if f.origin == "bundled" and f.text_mdi2 is None
}
joint = {stem(k) for k in MIT_FILES}
for s in [*todo, *family]:
    new = s in todo
    strict = s not in joint
    src_mdi2, src_ddi2 = todo[s] if new else (s + "_EN.mdi2", s + "_EN.ddi2")
    text, rows = load(B + src_mdi2)
    for r in rows:
        if r and PARAM.fullmatch(r[0]):
            p = pair.get((norm(r[9]), norm(r[10]))) if new else None
            if p and strict and not (same_numbers(r[9], p[0]) and same_numbers(r[10], p[1])):
                p = None
            r[9:11] = (
                p
                if p and (norm(r[9]), norm(r[10])) not in MANUAL
                else [tr(r[9], s + " " + r[0], strict), tr(r[10], s + " " + r[0], strict)]
            )
        elif r and r[0] == "Language":
            r[1] = "English"
        else:
            r[:] = [tr(x, s + " mdi2 row", strict) for x in r]
    left = [x for r in rows for x in r if CJK.search(x)]
    dump(B + s + "_EN.mdi2", rows, text)
    if src_ddi2 is None:
        print(s, "new, no .ddi2 | mdi2 rows", len(rows), "| Chinese cells left:", len(left))
        continue
    text, drows = load(B + src_ddi2)
    for r in drows:
        if r and r[0] == "Language":
            r[1] = "English"
        else:
            r[:] = [tr(x, s + " ddi2 " + r[0], strict) for x in r]
    left += [x for r in drows for x in r if CJK.search(x)]
    dump(B + s + "_EN.ddi2", drows, text)
    print(
        s,
        "new" if new else "existing",
        "| mdi2 rows",
        len(rows),
        "ddi2 rows",
        len(drows),
        "| Chinese cells left:",
        len(left),
    )

print("\nmissing:", len(missing))
for k, w in missing.items():
    print("  ", w, "|", k)
print("\nfrom another drive family:", len(borrowed))
for k, (en, s, w) in borrowed.items():
    print("  ", w, "|", k[:70], "=>", en[:90], "| from", s)
print("\nwritten" if WRITE else "\ndry run")
