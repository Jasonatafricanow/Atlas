"""Attribute evidence to a single source line, without guessing speakers or years."""
import re
from datetime import datetime, timezone


LINE = re.compile(r"^\[(?P<date>(?:\d{4}-)?\d{2}-\d{2}) (?P<time>\d{2}:\d{2}(?::\d{2})?)\]\s*(?P<speaker>[^:：]+)[:：]")


QUOTED = object()   # a "↳ 引用 X：..." continuation: someone else's words, not the sender's


def attribution(document, evidence):
    text = document["text"]
    start, end = evidence["span"]
    offset = 0
    head = None          # last speaker-prefixed line seen so far
    heads, speakers = [], set()
    structured = False
    for line in text.splitlines(keepends=True):
        match = LINE.match(line)
        if match:
            head, structured = match, True
        if start < offset + len(line) and end > offset:
            if match:
                heads.append(match); speakers.add(match["speaker"].strip())
            elif line.strip().startswith("↳"):
                speakers.add(QUOTED)
            elif head is not None:
                # Continuation (e.g. a forwarded record line) belongs to the line that opened it.
                if not heads or heads[-1] is not head:
                    heads.append(head)
                speakers.add(head["speaker"].strip())
            else:
                speakers.add(None)
        offset += len(line)
    author = document.get("author")
    # "mixed" is a segment summary, never a speaker.
    fallback = {"speaker": author if author and author != "mixed" else None, "ts": document.get("ts") or None}
    if not structured:
        return fallback
    if len(speakers) != 1 or None in speakers or QUOTED in speakers:
        # Several speakers, quoted words or unprefixed text: do not guess.
        return {"speaker": None, "ts": document.get("ts") or None}
    result = dict(fallback, speaker=next(iter(speakers)))
    if len(heads) != 1:
        return result   # one speaker over several messages: keep the segment time
    match = heads[0]
    date = match["date"]
    if len(date) == 5:
        # Resolve a missing year only within the document's known time interval.
        try:
            first = datetime.fromisoformat(document["ts"])
            last = datetime.fromisoformat(document.get("meta", {}).get("ts_end") or document["ts"])
            candidates = [f"{year}-{date}" for year in range(first.year, last.year + 1)]
            candidates = [d for d in candidates if first.date() <= datetime.fromisoformat(d).date() <= last.date()]
            if len(candidates) != 1:
                return result
            date = candidates[0]
        except (ValueError, TypeError, KeyError):
            return result
    try:
        result["ts"] = datetime.fromisoformat(date + "T" + match["time"]).isoformat()
    except ValueError:
        pass
    return result


def statement_attribution(documents, evidence):
    values = [attribution(documents[e["doc_id"]], e) for e in evidence]
    return {key: values[0][key] if all(v[key] == values[0][key] for v in values) else None
            for key in ("speaker", "ts")}


def time_key(value):
    """Stable ordering key; explicit offsets compare in UTC, unknown sorts first.

    Naive timestamps retain their source wall-clock ordering. This does not add
    a timezone to stored source data or prove that naive/aware clocks agree.
    """
    try:
        moment = datetime.fromisoformat(value)
        moment = moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)
        return (1, moment.toordinal() * 86400 + moment.hour * 3600 + moment.minute * 60 + moment.second + moment.microsecond / 1000000)
    except (ValueError, TypeError, OverflowError):
        return (0, 0)
