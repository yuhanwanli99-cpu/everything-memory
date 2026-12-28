"""Extract an on-demand digest from one long memory, without generating new claims."""

import re

_END = re.compile(r"[。！？!?；;\r\n]+|\.(?=\s|$)")
_NUMBER = re.compile(r"\d")
_SIGNALS = (
    re.compile(r"决定|确定采用|选择了|结论|最终|改为|改成|取消|目标是|下一步|先做|计划先"),
    re.compile(
        r"反例|反而|失败|没能|未能|延期|超时|未通过|有误|错误|不支持|不成立|风险|报错|中断|但是|然而|不过"
    ),
    re.compile(
        r"不确定|未知|可能|或许|尚未|缺少|缺乏|待核实|待确认|有待|还需|不清楚|不足以|无从|无法|不能确认|没有记录|没有对照"
    ),
    re.compile(
        r"完成|通过|进展|落地|已经|实测|修复|上线|交付|耗时|用时|成功|统计|结果|提升|提高|减少|解决|验证"
    ),
)


def _sentences(text):
    start = 0
    for end in _END.finditer(text):
        sentence = text[start : end.end()].strip()
        if sentence:
            yield start, sentence
        start = end.end()
    if start < len(text):
        yield start, text[start:].strip()


def _excerpt(sentence, anchor, space):
    if len(sentence) <= space:
        return sentence
    # Keep context before the signal, including negations, and mark any cuts.
    width = space - 2
    start = max(0, min(anchor - width // 3, len(sentence) - width))
    end = start + width
    return ("…" if start else "") + sentence[start:end] + ("…" if end < len(sentence) else "")


def summarize(text: str) -> str:
    """Keep up to four verbatim passages in source order, capped at 180 characters."""
    if len(text) <= 180:
        return ""
    best = {}
    first = last = None
    for pos, sentence in _sentences(text):
        if not sentence or not any(c.isalnum() for c in sentence):
            continue
        last = (pos, sentence, 0)
        first = first or last
        # Prefer measured outcomes, then more recent statements. Keep at most
        # one pick per signal, so even a 100k-character entry uses bounded space.
        for i, pattern in enumerate(_SIGNALS):
            hit = pattern.search(sentence)
            if hit:
                rank = (bool(_NUMBER.search(sentence)), pos)
                if i not in best or rank > best[i][0]:
                    best[i] = (rank, (pos, sentence, hit.start()))
                break

    picks = {item[1]: item for _, item in best.values()}
    if not picks and first:
        picks = {item[1]: item for item in (first, last)}
    remaining = 180 - max(0, len(picks) - 1)
    excerpts = {}
    for pos, sentence, anchor in sorted(picks.values(), key=lambda item: len(item[1])):
        share = remaining // (len(picks) - len(excerpts))
        excerpts[pos] = _excerpt(sentence, anchor, share)
        remaining -= len(excerpts[pos])
    return "\n".join(excerpts[pos] for pos in sorted(excerpts))
