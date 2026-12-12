"""Figures and LaTeX table rows for the IPsec research supplement."""

from .ipsec import ARMS

NAMES = {
    "stock": "Stock IPsec",
    "padded": "Padded IPsec",
    "clock": "Paced IPsec",
    "hybrid": "Hybrid",
    "economy": "Economy",
    "plain": "Plain entry",
}


def draw(rows, block):
    """First occurrence of each label in the first complete held-out block."""
    sample = {r["arm"]: r["windows"] for r in rows if r["block"] == block}
    largest = max(
        abs(n) for windows in sample.values() for w in windows for _, n in w["outer"]
    )
    scale = 36 / max(1200, largest)
    sea, sand, muted = "#76dcce", "#f3bd81", "#bdd2dd"
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1090" height="620" viewBox="0 0 1090 620" role="img" aria-labelledby="heading desc">',
        '<title id="heading">A matched sample of encrypted traffic across five tunnel configurations</title>',
        '<desc id="desc">Pacing keeps IPsec uploads looking similar in each column. The downloads still show distinct activity patterns. The two nested designs send packets in both directions during idle intervals.</desc>',
        '<rect width="1090" height="620" rx="14" fill="#102b3c"/>',
        '<g font-family="system-ui, sans-serif">',
    ]

    def label(x, y, value, size=16, fill=muted, weight=450, anchor="start"):
        svg.append(
            f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" fill="{fill}" font-weight="{weight}">{value}</text>'
        )

    label(26, 34, "BREAKWATER   /   OUTER PACKETS", 16, sea, 700)
    label(
        1064,
        34,
        f"Block {block}   ·   16 ms one way   ·   1.8 s per panel",
        anchor="end",
    )
    subtitles = [
        "Single tunnel",
        "Sizes only",
        "Sizes + clock",
        "IPsec entry",
        "OpenVPN entry",
    ]
    for j, title in enumerate(["Idle", "Evenly spaced", "Burst"]):
        label(319 + 301 * j, 75, title, 18, "#f3f8fa", 600, "middle")
    for i, arm in enumerate(ARMS):
        y = 131 + i * 96
        label(26, y - 2, NAMES[arm], 18, "#f3f8fa", 650)
        label(26, y + 20, subtitles[i], 15)
        for j, key in enumerate(["idle", "even", "burst"]):
            x = 178 + 301 * j
            outer = next(w["outer"] for w in sample[arm] if w["label"] == key)
            svg.append(
                f'<rect x="{x}" y="{y - 42}" width="282" height="84" rx="5" fill="#173749"/>'
            )
            if not outer:
                label(x + 141, y + 5, "No packets", 15, muted, 450, "middle")
                continue
            svg.append(f'<path d="M{x} {y}h282" stroke="#688492"/>')
            for sign, color in [(1, sea), (-1, sand)]:
                path = " ".join(
                    f"M{x + ms * 282 / 1800:.2f} {y}v{-n * scale:.2f}"
                    for ms, n in outer
                    if n * sign > 0
                )
                if path:
                    svg.append(
                        f'<path d="{path}" fill="none" stroke="{color}" stroke-width="1.7"/>'
                    )
    label(26, 595, "Download ↑", 16, sea, 650)
    label(157, 595, "Upload ↓", 16, sand, 650)
    label(
        1064,
        595,
        "Time runs left to right. Height shows IPv4 bytes. Packets may overlap.",
        anchor="end",
    )
    return "\n".join(svg + ["</g>", "</svg>"]) + "\n"


def tables(main, control):
    """Each macro renders a body of table rows in the research supplement."""
    lines = ["% Generated from the IPsec traces by analysis.ipsec_report."]

    def table(name, rows):
        lines.append("\\newcommand{\\" + name + "}{%")
        lines.extend(" & ".join(row) + r"\\%" for row in rows)
        lines.append("}")

    labels, costs, controls = [], [], []
    for arm in ARMS:
        m = main["measurements"][arm]
        scores = m["models"]
        labels.append(
            [NAMES[arm]]
            + [
                str(scores[k]["correct"])
                for k in (
                    "upload_centroid",
                    "download_centroid",
                    "centroid",
                    "timing_centroid",
                    "rank_forest",
                )
            ]
        )
        costs.append(
            [NAMES[arm], f"{m['mb_hour']:.1f}", f"{m['mb_hour_by_label']['idle']:.1f}"]
            + [
                f"{m['latency_ms'][d + '_burst'][which]:.1f}"
                for d in ("up", "down")
                for which in ("median", "p95")
            ]
        )
    for arm in ("economy", "plain", "hybrid"):
        m = control["measurements"][arm]
        controls.append(
            [
                NAMES[arm],
                *[f"{m['traffic'][d]['mb_hour']:.1f}" for d in ("up", "down")],
                f"{m['mb_hour']:.1f}",
                f"{m['latency_ms']['down_burst']['p95']:.1f}",
            ]
        )
    table("directionResults", labels)
    table("latencyResults", costs)
    table("controlResults", controls)
    return "\n".join(lines) + "\n"
