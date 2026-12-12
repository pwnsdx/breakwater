"""Generate the README packet diagram for the first held-out interaction block."""

from .interactive import WINDOW_US, LABELS


def draw(rows):
    sample = {r["arm"]: r for r in rows if r["block"] == 8}
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1090" height="446" viewBox="0 0 1090 446" role="img" aria-labelledby="heading desc">',
        '<title id="heading">A single matched block of interactive traffic</title>',
        '<desc id="desc">Packet sizes along three 2.8 second timelines. The OpenVPN control has isolated bursts. The Paired lab policy adds irregular traffic. Breakwater sends a regular pattern across idle, serial and parallel activity.</desc>',
        '<rect width="1090" height="446" rx="14" fill="#102b3c"/>',
        '<g font-family="system-ui, sans-serif" fill="#f3f8fa">',
    ]

    def label(x, y, t, size=16, color="#f3f8fa", bold=500, anchor="start"):
        svg.append(
            f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" fill="{color}" font-weight="{bold}">{t}</text>'
        )

    label(26, 35, "BREAKWATER    /    ACCESS-LINK PACKETS", 16, "#76dcce", 700)
    label(
        1064,
        35,
        "Block 8     ·     16 ms one way     ·     2.8 s per panel",
        16,
        "#cee0ea",
        450,
        "end",
    )
    for j, title in enumerate(["Idle", "Serial requests", "Parallel requests"]):
        label(318 + 302 * j, 79, title, 18, "#f3f8fa", 600, "middle")
    for i, (arm, title) in enumerate(
        [("openvpn", "OpenVPN"), ("paired", "Paired"), ("after", "Breakwater")]
    ):
        base = 136 + 100 * i
        label(26, base + 1, title, 18, "#f3f8fa", 600)
        label(
            26, base + 23, ["Control", "DAITA lab", "Read-ahead"][i], 15, "#bdd2dd", 450
        )
        for j, key in enumerate(LABELS):
            x = 178 + 302 * j
            w = next(w for w in sample[arm]["windows"] if w["label"] == key)
            svg.append(
                f'<rect x="{x}" y="{base - 42}" width="280" height="84" rx="4" fill="#173749"/>'
            )
            svg.append(f'<path d="M{x} {base}h280" stroke="#688492"/>')
            for sign, color in [(1, "#76dcce"), (-1, "#f3bd81")]:
                path = " ".join(
                    f"M{x + t * 280 / WINDOW_US:.2f} {base}v{-n * 36 / 1340:.2f}"
                    for t, n in w["outer"]
                    if n * sign > 0
                )
                if path:
                    svg.append(
                        f'<path d="{path}" fill="none" stroke="{color}" stroke-width="1.55"/>'
                    )
    label(26, 418, "Download ↑", 16, "#76dcce", 600)
    label(157, 418, "Upload ↓", 16, "#f3bd81", 600)
    label(
        1064,
        418,
        "Time runs left to right. Height shows IPv4 bytes. Simultaneous packets can overlap.",
        16,
        "#cee0ea",
        450,
        "end",
    )
    return "\n".join(svg + ["</g>", "</svg>"]) + "\n"
