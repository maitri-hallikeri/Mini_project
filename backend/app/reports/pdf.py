"""PDF renderer for CLOUDSHIELD incident reports."""

from __future__ import annotations

import io
import os
import tempfile
from datetime import datetime
from typing import Any

# Configure matplotlib before import so it never tries to open a display.
os.environ.setdefault("MPLCONFIGDIR", tempfile.mkdtemp(prefix="mpl_"))
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.dates import DateFormatter  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

# ------------------------------------------------------------------ #
# Palette (matches frontend/src/App.css)
# ------------------------------------------------------------------ #
C_NAV = colors.HexColor("#0b1120")
C_PANEL = colors.HexColor("#111827")
C_ACCENT = colors.HexColor("#38bdf8")
C_RED = colors.HexColor("#ef4444")
C_AMBER = colors.HexColor("#f59e0b")
C_GREEN = colors.HexColor("#22c55e")
C_TEXT = colors.HexColor("#e2e8f0")
C_MUTED = colors.HexColor("#94a3b8")
C_BORDER = colors.HexColor("#263247")

LEVEL_COLORS = {
    "LOW": "#22c55e",
    "MEDIUM": "#f59e0b",
    "HIGH": "#f97316",
    "CRITICAL": "#ef4444",
}

W, H = A4  # 595.27 x 841.89 pt


# ------------------------------------------------------------------ #
# Helpers
# ------------------------------------------------------------------ #

def _fv(v: Any, unit: str = "", decimals: int = 1) -> str:
    if v is None:
        return "-"
    try:
        fmt = f"{float(v):.{decimals}f}"
    except (ValueError, TypeError):
        fmt = str(v)
    return f"{fmt}{unit}"


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.rstrip("Z"))
    except ValueError:
        return None


def _hms(ts: str | None) -> str:
    d = _parse(ts)
    return d.strftime("%H:%M:%S") if d else "-"


def _ymdhm(ts: str | None) -> str:
    d = _parse(ts)
    return d.strftime("%Y-%m-%d %H:%M") if d else "-"


def _level_color(level: str | None) -> str:
    return LEVEL_COLORS.get(level or "", "#94a3b8")


# ------------------------------------------------------------------ #
# Chart generators (return PNG bytes)
# ------------------------------------------------------------------ #

def _traffic_chart(traffic: list[dict], inc: dict) -> bytes:
    fig, ax = plt.subplots(figsize=(7.0, 2.6))
    fig.patch.set_facecolor("#0b1120")
    ax.set_facecolor("#111827")

    times = [_parse(w["window_start"]) for w in traffic]
    rps = [w.get("requests_per_sec") or 0 for w in traffic]
    blocked = [(w.get("status_4xx_rate") or 0) * (w.get("requests_per_sec") or 0) for w in traffic]

    if times:
        ax.plot(times, rps, color="#38bdf8", linewidth=1.5, label="req/s")
        ax.fill_between(times, rps, alpha=0.15, color="#38bdf8")
        ax.plot(times, blocked, color="#ef4444", linewidth=1.5, label="blocked/s")

    for key, label, color in [
        ("attack_start", "Attack", "#f59e0b"),
        ("detected_at", "Detected", "#a78bfa"),
        ("mitigated_at", "Mitigated", "#ef4444"),
        ("recovered_at", "Recovered", "#22c55e"),
    ]:
        t = _parse(inc.get(key))
        if t:
            ax.axvline(t, color=color, linewidth=1.0, linestyle="--", alpha=0.8)
            ax.text(t, ax.get_ylim()[1] * 0.95, label, color=color, fontsize=6, rotation=90, va="top", ha="right")

    ax.set_xlabel("Time", color="#94a3b8", fontsize=7)
    ax.set_ylabel("req/s", color="#94a3b8", fontsize=7)
    ax.tick_params(colors="#64748b", labelsize=6)
    ax.xaxis.set_major_formatter(DateFormatter("%H:%M:%S"))
    for spine in ax.spines.values():
        spine.set_edgecolor("#263247")
    ax.legend(fontsize=7, facecolor="#111827", edgecolor="#263247", labelcolor="#e2e8f0")
    ax.grid(alpha=0.15, color="#334155")
    ax.set_title("Traffic: requests/s and blocked/s", color="#e2e8f0", fontsize=8, pad=4)
    fig.autofmt_xdate(rotation=30, ha="right")
    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=160, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf.read()


def _risk_chart(risk: list[dict]) -> bytes:
    fig, ax = plt.subplots(figsize=(7.0, 2.2))
    fig.patch.set_facecolor("#0b1120")
    ax.set_facecolor("#111827")

    times = [_parse(r["window_start"]) for r in risk]
    scores = [r.get("score") or 0 for r in risk]
    dot_colors = [_level_color(r.get("level")) for r in risk]

    if times:
        ax.plot(times, scores, color="#38bdf8", linewidth=1.2, zorder=2)
        ax.fill_between(times, scores, alpha=0.12, color="#38bdf8")
        ax.scatter(times, scores, c=dot_colors, s=20, zorder=3)

    for y, label, color in [(30, "MEDIUM", "#f59e0b"), (60, "HIGH", "#f97316"), (85, "CRITICAL", "#ef4444")]:
        ax.axhline(y, color=color, linewidth=0.6, linestyle="--", alpha=0.6)
        ax.text(times[0] if times else 0, y + 1, label, color=color, fontsize=5)

    ax.set_ylim(0, 105)
    ax.set_xlabel("Time", color="#94a3b8", fontsize=7)
    ax.set_ylabel("Score", color="#94a3b8", fontsize=7)
    ax.tick_params(colors="#64748b", labelsize=6)
    ax.xaxis.set_major_formatter(DateFormatter("%H:%M:%S"))
    for spine in ax.spines.values():
        spine.set_edgecolor("#263247")
    ax.grid(alpha=0.15, color="#334155")
    ax.set_title("Risk score over time", color="#e2e8f0", fontsize=8, pad=4)
    fig.autofmt_xdate(rotation=30, ha="right")
    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=160, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf.read()


# ------------------------------------------------------------------ #
# ReportLab drawing helpers
# ------------------------------------------------------------------ #

def _draw_header(c: canvas.Canvas, report: dict) -> None:
    inc = report["incident"]
    gen = report.get("generated_at", "")
    short_id = inc["id"][:8] if inc.get("id") else "?"
    date_str = _ymdhm(gen)
    status = inc.get("status", "OPEN")
    status_color = C_GREEN if status == "CLOSED" else C_AMBER

    # Navy band
    c.setFillColor(C_NAV)
    c.rect(0, H - 60, W, 60, fill=1, stroke=0)

    # Shield icon (simple vector polygon)
    c.setFillColor(C_ACCENT)
    sx, sy = 20, H - 42
    c.setLineWidth(0)
    path = c.beginPath()
    path.moveTo(sx, sy + 20)
    path.lineTo(sx + 14, sy + 20)
    path.lineTo(sx + 14, sy + 6)
    path.lineTo(sx + 7, sy)
    path.lineTo(sx, sy + 6)
    path.close()
    c.drawPath(path, fill=1, stroke=0)

    # CLOUDSHIELD wordmark
    c.setFillColor(C_ACCENT)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, H - 24, "CLOUDSHIELD")

    # Title
    c.setFillColor(C_TEXT)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(40, H - 42, "Attack Run Report")

    # Short info right side
    c.setFillColor(C_MUTED)
    c.setFont("Helvetica", 8)
    c.drawRightString(W - 15, H - 20, f"ID: {short_id}  |  {date_str}")

    # Status pill
    pill_w, pill_h = 70, 14
    pill_x = W - pill_w - 15
    pill_y = H - 48
    c.setFillColor(status_color)
    c.roundRect(pill_x, pill_y, pill_w, pill_h, 4, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 7)
    c.drawCentredString(pill_x + pill_w / 2, pill_y + 4, status)


def _draw_footer(c: canvas.Canvas, page: int, total: int, gen: str) -> None:
    c.setFillColor(C_BORDER)
    c.rect(0, 0, W, 20, fill=1, stroke=0)
    c.setFillColor(C_MUTED)
    c.setFont("Helvetica", 6)
    gen_str = _ymdhm(gen) if gen else "-"
    c.drawString(10, 6, f"Generated by CLOUDSHIELD {gen_str}. Lab simulation on a single machine; attack traffic is simulated.")
    c.drawRightString(W - 10, 6, f"Page {page} of {total}")


def _draw_verdict(c: canvas.Canvas, report: dict, y: float) -> float:
    inc = report["incident"]
    summ = report.get("summary", {})
    det = inc.get("detection_latency_s")
    mit = inc.get("mitigation_latency_s")
    leg = summ.get("legit_success_pct")
    parts = []
    if det is not None:
        parts.append(f"Attack detected in {det:.1f} s")
    if mit is not None:
        parts.append(f"mitigated in {mit:.1f} s")
    if leg is not None:
        parts.append(f"legitimate users {leg:.1f}% served")
    verdict = "  |  ".join(parts) if parts else "Incident recorded."

    c.setFillColor(C_PANEL)
    c.rect(10, y - 20, W - 20, 24, fill=1, stroke=0)
    lvl = inc.get("peak_risk_level", "HIGH")
    c.setFillColor(colors.HexColor(_level_color(lvl)))
    c.rect(10, y - 20, 4, 24, fill=1, stroke=0)
    c.setFillColor(C_TEXT)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(20, y - 12, verdict)
    return y - 32


def _draw_kpi_tiles(c: canvas.Canvas, report: dict, y: float) -> float:
    inc = report["incident"]
    summ = report.get("summary", {})
    tiles = [
        ("Peak req/s", _fv(summ.get("peak_requests_per_sec"))),
        ("Peak blocked/s", _fv(summ.get("peak_blocked_per_sec"))),
        ("Detection latency", _fv(inc.get("detection_latency_s"), " s")),
        ("Mitigation latency", _fv(inc.get("mitigation_latency_s"), " s")),
        ("Recovery time", _fv(inc.get("recovery_time_s"), " s")),
        ("Legit success", _fv(summ.get("legit_success_pct"), "%")),
        ("Availability", _fv(summ.get("availability_pct"), "%")),
        ("Offending IPs", str(len(inc.get("offending_ips") or []))),
    ]
    n = 4
    tile_w = (W - 20) / n
    tile_h = 44
    for i, (label, value) in enumerate(tiles):
        row, col = divmod(i, n)
        tx = 10 + col * tile_w
        ty = y - row * (tile_h + 4) - tile_h
        c.setFillColor(C_PANEL)
        c.roundRect(tx + 2, ty, tile_w - 4, tile_h, 4, fill=1, stroke=0)
        c.setFillColor(C_MUTED)
        c.setFont("Helvetica", 7)
        c.drawCentredString(tx + tile_w / 2, ty + tile_h - 11, label)
        c.setFillColor(C_ACCENT)
        c.setFont("Helvetica-Bold", 15)
        c.drawCentredString(tx + tile_w / 2, ty + 10, value)
    return y - 2 * (tile_h + 4) - 8


def _draw_phase_bar(c: canvas.Canvas, phases: list[dict], y: float) -> float:
    if not phases:
        return y - 20
    starts = [_parse(p["start"]) for p in phases]
    ends = [_parse(p["end"]) for p in phases]
    if not any(starts) or not any(ends):
        return y - 20

    t0 = min(s for s in starts if s)
    t1 = max(e for e in ends if e)
    total_s = (t1 - t0).total_seconds() or 1

    bar_x, bar_w, bar_h = 10, W - 20, 24
    bar_y = y - bar_h - 10
    phase_colors = ["#263247", "#7f1d1d", "#78350f", "#166534", "#1e3a5f", "#1e293b"]

    for i, (phase, ps, pe) in enumerate(zip(phases, starts, ends, strict=False)):
        if ps is None or pe is None:
            continue
        px = bar_x + (ps - t0).total_seconds() / total_s * bar_w
        pw = (pe - ps).total_seconds() / total_s * bar_w
        pc = phase_colors[i % len(phase_colors)]
        c.setFillColor(colors.HexColor(pc))
        c.rect(px, bar_y, pw, bar_h, fill=1, stroke=0)
        dur = (pe - ps).total_seconds()
        label = f"{phase['name']} ({dur:.0f}s)"
        if pw > 30:
            c.setFillColor(C_TEXT)
            c.setFont("Helvetica", 6)
            c.drawCentredString(px + pw / 2, bar_y + 8, label[:22])

    c.setFillColor(C_BORDER)
    c.rect(bar_x, bar_y, bar_w, bar_h, fill=0, stroke=1)
    c.setFillColor(C_MUTED)
    c.setFont("Helvetica", 7)
    c.drawString(bar_x, bar_y - 10, "Phase timeline (proportional to duration)")
    return bar_y - 18


def _draw_section_title(c: canvas.Canvas, title: str, y: float) -> float:
    c.setFillColor(C_ACCENT)
    c.rect(10, y - 2, W - 20, 1, fill=1, stroke=0)
    c.setFillColor(C_ACCENT)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(10, y + 2, title)
    return y - 14


def _draw_table(c: canvas.Canvas, headers: list[str], rows: list[list[str]], y: float, col_widths: list[float] | None = None) -> float:
    usable = W - 20
    if col_widths is None:
        cw = usable / max(len(headers), 1)
        col_widths = [cw] * len(headers)

    row_h = 13
    # Header
    c.setFillColor(C_BORDER)
    c.rect(10, y - row_h, usable, row_h, fill=1, stroke=0)
    c.setFillColor(C_MUTED)
    c.setFont("Helvetica-Bold", 7)
    x = 10
    for h, cw in zip(headers, col_widths, strict=False):
        c.drawString(x + 2, y - row_h + 4, h[:int(cw / 5.5)])
        x += cw
    y -= row_h
    # Rows
    for ri, row in enumerate(rows):
        if y < 30:
            break
        c.setFillColor(C_PANEL if ri % 2 == 0 else colors.HexColor("#0d1826"))
        c.rect(10, y - row_h, usable, row_h, fill=1, stroke=0)
        c.setFillColor(C_TEXT)
        c.setFont("Helvetica", 6.5)
        x = 10
        for cell, cw in zip(row, col_widths, strict=False):
            cell_str = str(cell or "-")[:int(cw / 4.5)]
            c.drawString(x + 2, y - row_h + 4, cell_str)
            x += cw
        y -= row_h
    return y - 4


def _draw_timeline(c: canvas.Canvas, timeline: list[dict], y: float) -> float:
    dot_colors_map = {
        "attack": "#f59e0b",
        "detection": "#a78bfa",
        "mitigation": "#38bdf8",
        "replica": "#f97316",
        "recovery": "#22c55e",
    }
    for item in timeline:
        if y < 30:
            break
        kind = item.get("kind", "")
        dot_c = dot_colors_map.get(kind, "#94a3b8")
        c.setFillColor(colors.HexColor(dot_c))
        c.circle(16, y - 3, 3, fill=1, stroke=0)
        c.setFillColor(C_MUTED)
        c.setFont("Helvetica", 6)
        ts_str = _hms(item.get("time"))
        c.drawString(23, y - 6, ts_str)
        c.setFillColor(C_TEXT)
        c.setFont("Helvetica", 7)
        text = str(item.get("text", ""))[:100]
        c.drawString(65, y - 6, text)
        y -= 14
    return y


# ------------------------------------------------------------------ #
# Main entry
# ------------------------------------------------------------------ #

def render_pdf(report: dict) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("CLOUDSHIELD Attack Run Report")

    inc = report["incident"]
    gen = report.get("generated_at", "")
    short_id = inc.get("id", "?")[:8]

    # --- Page 1 ---
    c.setFillColor(C_NAV)
    c.rect(0, 0, W, H, fill=1, stroke=0)

    _draw_header(c, report)
    y = H - 70

    y = _draw_verdict(c, report, y)
    y -= 4
    y = _draw_kpi_tiles(c, report, y)
    y -= 4

    # Phase bar
    if report.get("phases"):
        y = _draw_phase_bar(c, report["phases"], y)
    y -= 4

    # Traffic chart
    if report.get("traffic"):
        try:
            img_bytes = _traffic_chart(report["traffic"], inc)
            img_buf = io.BytesIO(img_bytes)
            img_h = 110
            if y - img_h > 20:
                c.drawImage(img_buf, 10, y - img_h, width=W - 20, height=img_h)
                y -= img_h + 4
        except Exception:  # noqa: BLE001
            pass

    # Risk chart
    if report.get("risk"):
        try:
            img_bytes2 = _risk_chart(report["risk"])
            img_buf2 = io.BytesIO(img_bytes2)
            img_h2 = 95
            if y - img_h2 > 20:
                c.drawImage(img_buf2, 10, y - img_h2, width=W - 20, height=img_h2)
                y -= img_h2 + 4
        except Exception:  # noqa: BLE001
            pass

    _draw_footer(c, 1, 2, gen)
    c.showPage()

    # --- Page 2 ---
    c.setFillColor(C_NAV)
    c.rect(0, 0, W, H, fill=1, stroke=0)

    # Slim header on page 2
    c.setFillColor(C_NAV)
    c.rect(0, H - 25, W, 25, fill=1, stroke=0)
    c.setFillColor(C_ACCENT)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(10, H - 17, "CLOUDSHIELD - Attack Run Report")
    c.setFillColor(C_MUTED)
    c.setFont("Helvetica", 7)
    c.drawRightString(W - 10, H - 17, f"ID: {short_id}")

    y = H - 35

    # How it was detected
    y = _draw_section_title(c, "How it was detected", y)
    peak = report.get("peak", {})
    if peak:
        sigs = peak.get("triggered_signals", [])
        if sigs:
            headers = ["Signal", "Observed", "Threshold / Baseline", "Description"]
            widths = [110, 55, 80, 220]
            rows = []
            for s in sigs[:8]:
                ref = str(s.get("threshold") or s.get("baseline_value") or "-")
                rows.append([
                    s.get("name", "-")[:22],
                    _fv(s.get("observed_value")),
                    ref[:18],
                    str(s.get("description") or "-")[:48],
                ])
            y = _draw_table(c, headers, rows, y, widths)
        detectors = ", ".join(peak.get("detectors_used") or []) or "-"
        c.setFillColor(C_MUTED)
        c.setFont("Helvetica", 7)
        c.drawString(10, y, f"Detectors used: {detectors[:80]}")
        y -= 10
        c.drawString(10, y, "Multi-signal rule: HIGH requires at least 2 triggered signals, CRITICAL at least 3.")
        y -= 14

    # How it was mitigated
    y = _draw_section_title(c, "How it was mitigated", y)
    mits = report.get("mitigations", [])
    if mits:
        headers2 = ["Type", "Target", "Status", "Meaning"]
        widths2 = [100, 90, 55, 220]
        rows2 = [[m["action_type"], m.get("target") or "-", m.get("status") or "-", m.get("meaning", "-")[:48]] for m in mits[:8]]
        y = _draw_table(c, headers2, rows2, y, widths2)
    else:
        c.setFillColor(C_MUTED)
        c.setFont("Helvetica", 7)
        c.drawString(10, y - 10, "No mitigation actions recorded.")
        y -= 18

    # Offending IPs chips
    ips = inc.get("offending_ips") or []
    if ips:
        c.setFillColor(C_MUTED)
        c.setFont("Helvetica", 7)
        c.drawString(10, y, "Offending IPs:")
        cx = 90
        for ip in ips[:8]:
            ip_str = str(ip)
            ip_w = len(ip_str) * 5 + 8
            c.setFillColor(colors.HexColor("#7f1d1d"))
            c.roundRect(cx, y - 2, ip_w, 11, 3, fill=1, stroke=0)
            c.setFillColor(C_RED)
            c.setFont("Helvetica", 6.5)
            c.drawString(cx + 4, y + 2, ip_str)
            cx += ip_w + 4
        y -= 16

    # Recovery
    y = _draw_section_title(c, "Recovery", y)
    rec_at = inc.get("recovered_at")
    c.setFillColor(C_TEXT)
    c.setFont("Helvetica", 7)
    c.drawString(10, y, f"Rules rolled back at: {_hms(rec_at) if rec_at else 'not yet'}.  "
                         f"Recovery time (detect to rollback): {_fv(inc.get('recovery_time_s'), ' s')}")
    y -= 12
    revs = report.get("replica_events", [])
    if revs:
        y = _draw_table(c, ["Time", "Replica", "Action", "Result"],
                        [[_hms(r["time"]), r["replica_id"], r["action"], "OK" if r["success"] else "FAIL"] for r in revs[:6]],
                        y, [60, 60, 100, 60])
    else:
        c.setFillColor(C_MUTED)
        c.setFont("Helvetica", 7)
        c.drawString(10, y, "No replica events.")
        y -= 12

    # Parameters
    y = _draw_section_title(c, "Parameters used", y)
    params = report.get("parameters", {})
    param_rows = [[str(k), str(v)] for k, v in params.items()]
    if param_rows:
        half = len(param_rows) // 2 + 1
        rows_left = param_rows[:half]
        rows_right = param_rows[half:]
        y_start = y
        for label, val in rows_left:
            if y < 60:
                break
            c.setFillColor(C_MUTED)
            c.setFont("Helvetica", 6.5)
            c.drawString(10, y, f"{label}:")
            c.setFillColor(C_TEXT)
            c.drawString(130, y, str(val))
            y -= 10
        y2 = y_start
        for label, val in rows_right:
            if y2 < 60:
                break
            c.setFillColor(C_MUTED)
            c.setFont("Helvetica", 6.5)
            c.drawString(W // 2, y2, f"{label}:")
            c.setFillColor(C_TEXT)
            c.drawString(W // 2 + 120, y2, str(val))
            y2 -= 10
        y = min(y, y2) - 4

    # Timeline
    y = _draw_section_title(c, "What happened, step by step", y)
    if report.get("timeline"):
        y = _draw_timeline(c, report["timeline"], y)

    _draw_footer(c, 2, 2, gen)
    c.showPage()

    c.save()
    buf.seek(0)
    return buf.read()
