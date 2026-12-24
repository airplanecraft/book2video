#!/usr/bin/env python3
"""封面缩略图验收工具（RSI P0-8：专用封面场景 + 320px 缩略图验收）。

封面 PNG 由 Remotion cover 场景静帧导出（1920×1080，见
templates/src/scenes.tsx CoverScene）。本脚本用 PIL 把封面缩放为
320px 宽缩略图，供验收 agent/人眼确认：主标题在信息流小图下仍可读、
焦点不被右下角时长角标遮挡。缩略图不可读 = 封面 P1（主标题看不清
升 P0），改标题字数/字号后重出。

用法：
  python3 scripts/cover.py thumb <cover.png> [out.png] [--width 320]
      [--ratio 16:10]   # 先中心裁到该比例再缩放（模拟 B站封面 16:10 裁切）
  python3 scripts/cover.py check <cover.png>
      # 只报尺寸/比例与 320px 下主标题建议（不代替人眼看图）

默认输出 <cover>-320.png。依赖 PIL（本机已装）。
"""
import argparse
import sys
from pathlib import Path

from PIL import Image


def thumb(src: Path, out: Path, width: int, ratio: str | None) -> Path:
    im = Image.open(src).convert("RGB")
    if ratio:
        rw, rh = (int(x) for x in ratio.split(":"))
        target = rw / rh
        w, h = im.size
        if w / h > target:  # 太宽，裁左右
            nw = int(h * target)
            im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
        else:  # 太高，裁上下
            nh = int(w / target)
            im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    height = round(im.height * width / im.width)
    im.resize((width, height), Image.LANCZOS).save(out)
    print(f"缩略图: {out}（{width}×{height}，源 {src}）")
    print("验收: 真看这张小图——主标题一眼可读、焦点完整、右下角无关键文字，"
          "才算过；看不清改封面（缩标题/放大字号），不许只看大图判过。")
    return out


def main():
    ap = argparse.ArgumentParser(description="封面 320px 缩略图生成/检查")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("thumb", help="生成 320px 宽缩略图")
    t.add_argument("src")
    t.add_argument("out", nargs="?")
    t.add_argument("--width", type=int, default=320)
    t.add_argument("--ratio", help="先中心裁切，如 16:10（B站封面比例）")
    c = sub.add_parser("check", help="报封面尺寸与比例")
    c.add_argument("src")
    a = ap.parse_args()

    src = Path(a.src)
    if not src.is_file():
        print(f"错误：封面不存在 {src}", file=sys.stderr)
        return 2
    if a.cmd == "check":
        im = Image.open(src)
        print(f"{src}: {im.width}×{im.height}，比例 {im.width/im.height:.3f}"
              f"（16:9=1.778，16:10=1.600）")
        if im.width < 1146:
            print("警告: 宽度 <1146，低于 B站封面推荐 1146×717")
        return 0
    out = Path(a.out) if a.out else src.with_name(src.stem + f"-{a.width}.png")
    thumb(src, out, a.width, a.ratio)
    return 0


if __name__ == "__main__":
    sys.exit(main())
