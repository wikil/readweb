"""Score a local source-aligned formula gold file against a single engine's raw pages."""

import argparse
import gzip
import json
import re
import tarfile
import unicodedata
from difflib import SequenceMatcher
from html import unescape
from pathlib import Path

from readweb.adapters.pdf.plugin_base import PageResult
from readweb.core.inline import split_math
from readweb.core.models import MathRun, TextRun

_MACRO_DEF_RE = re.compile(
    r"\\(?:re)?newcommand\*?\{\\([a-zA-Z]+)\}(?:\[0\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}"
)
_DEF_MACRO_RE = re.compile(
    r"\\def\\([a-zA-Z]+)\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}"
)


def load_macros(tex_src: Path | None) -> dict[str, str]:
    if tex_src is None or not tex_src.exists():
        return {}
    tex_text = ""
    if tex_src.is_dir():
        for p in sorted(tex_src.rglob("*.tex")):
            tex_text += "\n" + p.read_text(encoding="utf-8", errors="ignore")
    else:
        try:
            with tarfile.open(tex_src, "r:*") as tf:
                for m in tf.getmembers():
                    if m.name.endswith(".tex"):
                        f = tf.extractfile(m)
                        if f:
                            tex_text += "\n" + f.read().decode("utf-8", errors="ignore")
        except Exception:
            with gzip.open(tex_src, "rb") as gf:
                tex_text = gf.read().decode("utf-8", errors="ignore")
    macros: dict[str, str] = {}
    for pattern in (_MACRO_DEF_RE, _DEF_MACRO_RE):
        for name, body in pattern.findall(tex_text):
            if "#" not in body:
                macros[name] = body.strip()
    return macros


def expand_macros(value: str, macros: dict[str, str]) -> str:
    if not macros:
        return value
    for _ in range(3):
        updated = re.sub(
            r"\\([a-zA-Z]+)(?![a-zA-Z])",
            lambda m: macros.get(m.group(1), m.group(0)),
            value,
        )
        if updated == value:
            break
        value = updated
    return value


def tokens(value: str, macros: dict[str, str] | None = None) -> list[str]:
    if macros:
        value = expand_macros(value, macros)
    value = re.sub(r"\\(?:label|tag\*?)\{[^}]*\}", "", value)
    value = re.sub(r"\\begin\{(?:aligned|align\*?|array|gathered|gather\*?)\}(?:\{[^}]*\})?", "", value)
    value = re.sub(r"\\end\{(?:aligned|align\*?|array|gathered|gather\*?)\}", "", value)
    # Collapse nested single-group braces and upright-text commands (preserve bold/italic distinctions).
    for _ in range(3):
        value = re.sub(r"\{\\rm\s+([a-zA-Z0-9_-]+)\}", r"{\1}", value)
        value = re.sub(r"\\rm\s+([a-zA-Z0-9_-]+)", r"\1", value)
        value = re.sub(
            r"\\(?:mathrm|text|operatorname\*?)\{([^{}]+)\}",
            r"\1",
            value,
        )
        value = re.sub(r"\{\{([^{}]+)\}\}", r"{\1}", value)
    # Normalize common upright math operator commands to match \rm / \text forms (e.g. \min vs min).
    value = re.sub(r"\\(min|max|log|ln|exp|sin|cos|tan|inf|sup|lim|arg)\b", r"\1", value)
    value = re.sub(r"([_^])\{(\\[a-zA-Z]+|[a-zA-Z0-9*+-])\}", r"\1\2 ", value)
    aliases = {
        r"\rightarrow": r"\to",
        r"\vert": "|",
        r"\ast": "*",
        r"\dag": r"\dagger",
        r"\ldots": "...",
        r"\dots": "...",
        r"\cdots": "...",
    }
    ignored = {
        r"\left",
        r"\right",
        r"\big",
        r"\Big",
        r"\bigg",
        r"\Bigg",
        r"\bigl",
        r"\bigr",
        r"\Bigl",
        r"\Bigr",
        r"\displaystyle",
        r"\nonumber",
        r"\notag",
        r"\nolimits",
        r"\limits",
        r"\quad",
        r"\qquad",
        r"\,",
        r"\!",
        r"\;",
        r"\:",
        "\\ ",
        "&",
        r"\\",
    }
    raw_tokens = [
        aliases.get(t, t)
        for t in re.findall(r"\\[a-zA-Z]+|\\.|[^\s]", value)
        if t not in ignored
    ]
    # Remove trailing sentence punctuation (e.g. '.' or ',') from display equations.
    while raw_tokens and raw_tokens[-1] in {".", ","}:
        raw_tokens.pop()
    return raw_tokens


def distance(a, b):
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(
                min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (x != y))
            )
        previous = current
    return previous[-1]


def candidates(page: PageResult):
    result: list[tuple[str, str, str, str]] = []
    plain_blocks: list[str] = []
    previous = ""
    display_seq: list[tuple[str, str]] = []
    for block in page.blocks:
        if block.latex:
            result.append((block.latex, previous, "", "display"))
            display_seq.append((block.latex, previous))
            # Allow multi-line align equations split into 2..4 consecutive display blocks.
            for k in range(2, min(5, len(display_seq) + 1)):
                joined = " ".join(eq for eq, _ in display_seq[-k:])
                ctx = display_seq[-k][1]
                result.append((joined, ctx, "", "display_multi"))
            continue
        display_seq.clear()
        runs = block.runs
        if block.table_html:
            runs = split_math(unescape(re.sub(r"<[^>]+>", " ", block.table_html)))
        full_text = "".join(r.latex if isinstance(r, MathRun) else r.text for r in runs)
        if full_text:
            plain_blocks.append(full_text)
        math_indices = [i for i, r in enumerate(runs) if isinstance(r, MathRun)]
        for i in math_indices:
            run = runs[i]
            assert isinstance(run, MathRun)
            left = " ".join(t.text for t in runs[:i] if isinstance(t, TextRun))
            right = " ".join(t.text for t in runs[i + 1 :] if isinstance(t, TextRun))
            result.append((run.latex, left, right, "inline"))
        # Also allow adjacent MathRuns joined by short punctuation/connectors (e.g. "$a$, $b$" or "$B$($L$)").
        for idx_pos, start_i in enumerate(math_indices):
            combined = runs[start_i].latex  # type: ignore[union-attr]
            for end_pos in range(idx_pos + 1, min(len(math_indices), idx_pos + 5)):
                end_i = math_indices[end_pos]
                between = "".join(
                    r.text for r in runs[math_indices[end_pos - 1] + 1 : end_i] if isinstance(r, TextRun)
                )
                if len(between) > 6 or not re.fullmatch(r"[\s,;:/()=+-]*", between):
                    break
                combined = combined + between + runs[end_i].latex  # type: ignore[union-attr]
                left = " ".join(t.text for t in runs[:start_i] if isinstance(t, TextRun))
                right = " ".join(t.text for t in runs[end_i + 1 :] if isinstance(t, TextRun))
                result.append((combined, left, right, "inline_multi"))
        previous = " ".join(r.text for r in runs if isinstance(r, TextRun))[-160:]
    return result, plain_blocks


def context_words(value: str):
    # Strip TeX layout noise like \begin{tabular}{ccc} when computing context similarity.
    cleaned = re.sub(r"\\(?:begin|end)\{[^}]*\}(?:\{[^}]*\})?", " ", value)
    cleaned = re.sub(r"\\[a-zA-Z]+", " ", cleaned)
    return re.findall("[a-z]+", unicodedata.normalize("NFKC", cleaned).casefold())


def _plain_readable_match(
    ref: dict, plain_blocks: list[str], macros: dict[str, str]
) -> bool:
    """Check if a numeric/identifier inline formula (>=3 chars) was emitted cleanly in matching context."""
    toks = tokens(ref["latex"], macros)
    if not toks or any(t.startswith("\\") for t in toks):
        return False
    plain_target = "".join(toks).replace(r"\_", "_")
    norm_target = re.sub(r"\s+", "", plain_target).casefold()
    if len(norm_target) < 3:
        return False
    ctx = set(context_words(ref["left"])[-5:] + context_words(ref["right"])[:5])
    for blk in plain_blocks:
        if norm_target not in re.sub(r"\s+", "", blk).casefold():
            continue
        if not ctx or (ctx & set(context_words(blk))):
            return True
    return False


def _best_match(
    ref: dict,
    expected: list[str],
    cands: list[tuple[str, str, str, str]],
    macros: dict[str, str],
    allowed_kinds: set[str],
):
    options = []
    for latex, left, right, kind in cands:
        if kind not in allowed_kinds:
            continue
        a = SequenceMatcher(
            None, context_words(ref["left"]), context_words(left)[-7:]
        ).ratio()
        b = SequenceMatcher(
            None, context_words(ref["right"]), context_words(right)[:7]
        ).ratio()
        options.append((max(a, b), distance(expected, tokens(latex, macros)), latex))
    anchored = [r for r in options if r[0] >= 0.5]
    eligible = anchored or (
        options
        if ref["kind"] == "display" or not context_words(ref["left"] + ref["right"])
        else []
    )
    if eligible:
        return min(eligible, key=lambda r: (r[1], -r[0]))
    return (0.0, len(expected), None)


def score(gold, raw_dir: Path, macros: dict[str, str] | None = None):
    macros = macros or {}
    pages = {
        n: candidates(
            PageResult.model_validate_json((raw_dir / f"p{n:04}.json").read_bytes())
        )
        for n in {r["page"] for r in gold}
    }
    results = []
    for ref in gold:
        expected = tokens(ref["latex"], macros)
        cands, plain_blocks = pages[ref["page"]]

        strict_ctx, strict_ed, strict_actual = _best_match(
            ref, expected, cands, macros, {ref["kind"]}
        )
        strict_ok = strict_actual is not None and strict_ed == 0

        multi_kinds = (
            {"display", "display_multi"}
            if ref["kind"] == "display"
            else {"inline", "inline_multi"}
        )
        read_ctx, read_ed, read_actual = _best_match(
            ref, expected, cands, macros, multi_kinds
        )
        readable_ok = strict_ok or (read_actual is not None and read_ed == 0)
        if not readable_ok and ref["kind"] == "inline":
            if _plain_readable_match(ref, plain_blocks, macros):
                readable_ok = True
                read_actual = "[plain-text]"
                read_ed = 0

        results.append(
            dict(
                **ref,
                actual=strict_actual,
                edit_distance=strict_ed,
                correct=strict_ok,
                readable_actual=read_actual,
                readable_edit_distance=read_ed,
                readable_correct=readable_ok,
                context_score=round(max(strict_ctx, read_ctx), 2),
            )
        )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gold", type=Path)
    parser.add_argument("raw", type=Path)
    parser.add_argument("--tex-src", type=Path, help="Optional arXiv .tar.gz or dir for macro expansion")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    macros = load_macros(args.tex_src)
    results = score(json.loads(args.gold.read_text()), args.raw, macros)
    if args.output:
        args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    strict_n = sum(r["correct"] for r in results)
    readable_n = sum(r["readable_correct"] for r in results)
    print(f"strict={strict_n}/{len(results)} readable={readable_n}/{len(results)}")
