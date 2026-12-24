#!/usr/bin/env python3
"""对比度数值门：解析 templates/src/scenes.tsx 颜色 token，算前景/背景组合对比度。

正文/次要文字 >= 4.5:1，字幕主文字 >= 7:1（框架论证 P0-5/8）。
用法：python3 scripts/contrast_check.py [scenes.tsx 路径]
失败 exit 1。LINE 为边框装饰色，不作文字前景检查（单列说明）。
"""
import re
import sys
from pathlib import Path

BODY_MIN = 4.5
SUBTITLE_MIN = 7.0
# 文字前景 token（LINE 是边框/分隔线，非文字，排除）
FG_TOKENS = ['TXT', 'MUT', 'GREEN', 'ORANGE', 'BLUE', 'YEL', 'RED', 'PUR']
BG_TOKENS = ['BG', 'PANEL']
CODE_PANEL = '#fffdf7'  # terminal/code 场景内联面板底色（scenes.tsx 字面量）


def parse_tokens(text):
    """export const BG = '#f7f3ea', PANEL = '#ffffff', ...; 逐个抽 token。"""
    return {m.group(1): m.group(2).lower()
            for m in re.finditer(r"\b([A-Z][A-Z0-9_]*)\s*=\s*'(#[0-9a-fA-F]{3,8})'", text)}


def hex_rgb(h):
    h = h.lstrip('#')
    if len(h) == 3:
        h = ''.join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def luminance(rgb):
    def lin(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(fg_rgb, bg_rgb):
    l1, l2 = luminance(fg_rgb), luminance(bg_rgb)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def subtitle_combo(text, tokens):
    """字幕层：白字压半透明黑底，底色按最亮背景（BG/PANEL）合成取最差对比度。"""
    m = re.search(r"background:\s*'rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)'", text)
    fg_m = re.search(r"color:\s*'(#fff(?:fff)?)'", text)
    fg = hex_rgb(fg_m.group(1)) if fg_m else (255, 255, 255)
    if not m:
        return fg, (0, 0, 0), '未找到字幕 rgba 底色，按纯黑底估算'
    r, g, b, a = int(m.group(1)), int(m.group(2)), int(m.group(3)), float(m.group(4))
    worst = None
    for bg_name in BG_TOKENS:
        if bg_name not in tokens:
            continue
        base = hex_rgb(tokens[bg_name])
        eff = tuple(round(a * c + (1 - a) * base[i]) for i, c in enumerate((r, g, b)))
        if worst is None or ratio(fg, eff) < ratio(fg, worst[1]):
            worst = (bg_name, eff)
    return fg, worst[1], f'rgba({r},{g},{b},{a}) 合成于 {worst[0]} 之上（最差情形）'


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else \
        Path(__file__).resolve().parent.parent / 'templates' / 'src' / 'scenes.tsx'
    if not path.exists():
        print(f'找不到 {path}')
        return 2
    text = path.read_text(encoding='utf-8')
    tokens = parse_tokens(text)
    missing = [t for t in FG_TOKENS + BG_TOKENS if t not in tokens]
    if missing:
        print(f'scenes.tsx 缺颜色 token: {", ".join(missing)}（解析到 {sorted(tokens)}）')
        return 2

    rows = []  # (前景, 背景, 比值, 门槛)
    backgrounds = [(name, tokens[name]) for name in BG_TOKENS] + [('CODE_PANEL', CODE_PANEL)]
    for fg in FG_TOKENS:
        for bg_name, bg_hex in backgrounds:
            rows.append((f'{fg} {tokens[fg]}', f'{bg_name} {bg_hex}',
                         ratio(hex_rgb(tokens[fg]), hex_rgb(bg_hex)), BODY_MIN))
    fg_rgb, bg_rgb, note = subtitle_combo(text, tokens)
    rows.append(('SUBTITLE #ffffff', f'SUBTITLE_BG {note}', ratio(fg_rgb, bg_rgb), SUBTITLE_MIN))

    print(f'对比度检查 {path}')
    print(f'{"前景":<22}{"背景":<52}{"比值":>7}{"门槛":>7}  结果')
    failed = []
    for fg, bg, r, gate in rows:
        ok = r >= gate
        if not ok:
            failed.append((fg, bg, r, gate))
        print(f'{fg:<22}{bg:<52}{r:>6.2f}:1{gate:>6.1f}  {"✅" if ok else "❌ 不达标"}')
    if 'LINE' in tokens:
        print(f'注：LINE {tokens["LINE"]} 为边框装饰色，未作文字对比度检查。')
    print(f'结论：{len(rows) - len(failed)}/{len(rows)} 达标'
          + (f'，不达标 {len(failed)} 项：' + '；'.join(f'{f} on {b} = {r:.2f} < {g}' for f, b, r, g in failed)
             if failed else ''))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
