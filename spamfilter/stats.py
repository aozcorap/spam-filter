"""Bilanz: wie gut arbeitet der Filter? Rechnet nur aus dem Verlauf (decisions.jsonl)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

_FLAG = ("would_move", "moved")
BURST = 8  # so viele Meldungen in einer Minute gelten als Altbestand-Prüfung


def _week_start(ts: float, tz: tzinfo) -> str:
    d = datetime.fromtimestamp(ts, tz).date()
    return (d - timedelta(days=d.weekday())).isoformat()


def bilanz(rows: list[dict], tz: tzinfo = timezone.utc, weeks: int = 4) -> dict:
    """Ordnet jede Mail genau einer Gruppe zu und zählt je Woche (Wochenbeginn Montag).

    erkannt         Filter hat sie gemeldet und sie war wirklich Spam (du hast sie bestätigt,
                    oder sie wurde im Automatikbetrieb verschoben und nicht zurückgeholt)
    durchgerutscht  lag im Posteingang, der Filter hat sie geprüft und nicht gemeldet, du hast sie als Spam markiert
    provider        direkt vom Anbieter (IONOS) in den Spam-Ordner gelegt, der Filter hat sie nie gesehen (zählt nicht)
    fehlalarm       Filter hat sie gemeldet, du hast "kein Spam" gesagt
    geloescht       gemeldet und danach nicht mehr im Posteingang (in der Web-App gelöscht oder außerhalb weg; neutral)
    offen           gemeldet, du hast noch nicht entschieden
    """
    mails: dict[str, dict] = {}
    rows = sorted(rows, key=lambda r: r.get("ts", 0))
    # Ältere Einträge der einmaligen Altbestand-Prüfung haben keine Kennzeichnung:
    # sie erkennt man daran, dass viele Meldungen in derselben Minute stehen.
    per_min: dict[int, int] = {}
    for r in rows:
        if r.get("action") in _FLAG:
            per_min[r["ts"] // 60] = per_min.get(r["ts"] // 60, 0) + 1
    for r in rows:
        mid, act = r.get("mid"), r.get("action")
        if not mid or r.get("via") == "sweep":
            continue
        if act in _FLAG and per_min.get(r["ts"] // 60, 0) >= BURST:
            continue
        m = mails.setdefault(mid, {"ts": r["ts"], "flag": None, "spam": False, "ham": False, "deleted": False, "kept": False})
        if act in _FLAG and m["flag"] is None:
            m["flag"] = act
            m["frm"], m["subject"] = r.get("frm", ""), r.get("subject", "")
        elif act == "learned_spam":
            m["spam"] = True
        elif act in ("rescued", "learned_ham"):
            m["ham"] = True
        elif act == "deleted":
            m["deleted"] = True
        elif act == "gone":  # Engine: gemeldete Mail ist nicht mehr im Posteingang (außerhalb der Web-App weg)
            m["gone"] = True
        elif act == "kept":
            m["kept"] = True
    per: dict[str, dict] = {}
    offen: list[dict] = []
    for mid, m in mails.items():
        if m["flag"] is None and not m["spam"]:
            continue  # normale Mail, nicht gemeldet, nicht als Spam markiert
        if m["flag"] and m["ham"]:
            kind = "fehlalarm"
        elif m["flag"] and (m["spam"] or m["flag"] == "moved"):
            kind = "erkannt"
        elif m["flag"] and (m["deleted"] or m.get("gone")):
            kind = "geloescht"  # neutral: gelöscht oder verschoben, ohne dass du es gesagt hast
        elif m["flag"]:
            kind = "offen"
        elif m["kept"]:
            kind = "durchgerutscht"
        else:
            kind = "provider"  # nie im Posteingang geprüft: der Anbieter (IONOS) hat sie direkt aussortiert
        if kind == "offen":
            offen.append({"mid": mid, "ts": m["ts"], "frm": m.get("frm", ""), "subject": m.get("subject", "")})
        w = per.setdefault(_week_start(m["ts"], tz), {"erkannt": 0, "durchgerutscht": 0, "fehlalarm": 0, "geloescht": 0, "offen": 0, "provider": 0})
        w[kind] += 1
    keys = sorted(per, reverse=True)[:weeks]
    rows_out = [{"woche": k, **per[k]} for k in keys]
    total = {c: sum(per[k][c] for k in per) for c in ("erkannt", "durchgerutscht", "fehlalarm", "geloescht", "offen", "provider")}
    offen.sort(key=lambda o: o["ts"], reverse=True)
    return {"wochen": rows_out, "gesamt": total, "text": _text(total), "offen": offen}


def _text(t: dict) -> str:
    spam = t["erkannt"] + t["durchgerutscht"]
    flagged = t["erkannt"] + t["fehlalarm"]
    weg = t["geloescht"]
    if spam + t["fehlalarm"] == 0:
        return "Noch keine Daten. Die Bilanz füllt sich, sobald du Mails als Spam markierst oder der Filter etwas meldet."
    parts = []
    if spam:
        parts.append(f"Von {spam} Spam-Mails hat der Filter {t['erkannt']} erkannt ({round(100 * t['erkannt'] / spam)} %).")
    if flagged:
        parts.append(f"{t['fehlalarm']} Fehlalarm{'e' if t['fehlalarm'] != 1 else ''} bei {flagged} Meldungen.")
    else:
        parts.append("Bisher keine Meldungen entschieden.")
    if t.get("provider"):
        parts.append(f"{t['provider']} Spam-Mails hat schon IONOS direkt aussortiert (zählen nicht mit).")
    if weg:
        parts.append(f"{weg} gemeldete Mail{'s' if weg != 1 else ''} hast du gelöscht (zählt weder als Spam noch als Fehler).")
    if t["offen"]:
        parts.append(f"{t['offen']} Meldung{'en' if t['offen'] != 1 else ''} noch offen.")
    return " ".join(parts)
