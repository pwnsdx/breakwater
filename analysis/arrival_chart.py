"""A signed latency difference for every complete held-out pair."""

from math import ceil, floor


def draw(results):
    groups = [
        ("fixed", "down_burst_p95", "Burst download p95"),
        ("interactive", "serial", "Four serial requests"),
        ("interactive", "parallel", "Four parallel requests"),
    ]
    series = [results[name]["paired"].get(key) for name, key, _ in groups]
    values = [v for s in series if s for v in s["reductions_ms"]]
    step = max(20, 10 * ceil(max(map(abs, values), default=0) / 30))
    top = max(step, step * ceil(max(values, default=0) / step))
    bottom = min(-step, step * floor(min(values, default=0) / step))

    def y(ms):
        return round(109 + 226 * (top - ms) / (top - bottom), 2)

    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1090" height="420" viewBox="0 0 1090 420" role="img" aria-labelledby="heading desc">',
        '<title id="heading">Time saved by an extra preview in each matched block</title>',
        '<desc id="desc">The higher a point lies above zero, the sooner the extra preview finished. Points below zero mark regressions. Each panel uses the same scale.</desc>',
        '<rect width="1090" height="420" rx="14" fill="#102b3c"/>',
        '<g font-family="system-ui, sans-serif">',
    ]
    teal, amber, muted = "#76dcce", "#f3bd81", "#bdd2dd"

    def label(x, at, title, size=16, fill=muted, weight=450, anchor="start"):
        svg.append(
            f'<text x="{x}" y="{at}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}">{title}</text>'
        )

    label(26, 35, "BREAKWATER   /   TIME SAVED PER PAIR  (ms)", 16, teal, 700)
    label(1064, 35, "Ordinary read-ahead minus extra preview", anchor="end")
    for ms in range(bottom, top + 1, step):
        label(65, y(ms) + 5, f"{ms:+}" if ms else "0", anchor="end")
    for i, ((name, _, title), s) in enumerate(zip(groups, series, strict=True)):
        start = 80 + 333 * i
        center = start + 157
        label(center, 79, title, 19, "#f3f8fa", 600, "middle")
        svg.append(
            f'<rect x="{start}" y="98" width="314" height="248" rx="5" fill="#173749"/>'
        )
        for ms in range(bottom, top + 1, step):
            color = "#3b5868" if ms else "#c5dbe6"
            svg.append(f'<path d="M{start} {y(ms)}h314" stroke="{color}"/>')
        if not s:
            label(center, 175, "No matched sessions", anchor="middle")
            continue
        for block, ms in zip(
            results[name]["held_out"], s["reductions_ms"], strict=True
        ):
            x = start + 14.5 + (block - 12) * 15
            color = teal if ms > 0 else amber if ms < 0 else muted
            svg.append(
                f'<path d="M{x} {y(0)}V{y(ms)}" stroke="{color}" stroke-width="2.5"/><circle cx="{x}" cy="{y(ms)}" r="4" fill="{color}"><title>Block {block} · {ms:+.3f} ms</title></circle>'
            )
        label(
            center,
            371,
            f"{s['earlier']}/{len(s['reductions_ms'])} faster   ·   median {s['median_reduction_ms']:+.1f} ms",
            17,
            "#f3f8fa",
            550,
            "middle",
        )
    label(26, 401, "+ Faster", 16, teal, 650)
    label(132, 401, "− Slower", 16, amber, 650)
    label(
        1064,
        401,
        "Blocks 12–31 from left to right   ·   Separate fixed and interactive studies",
        anchor="end",
    )
    svg.append("</g></svg>")
    return "\n".join(svg) + "\n"
