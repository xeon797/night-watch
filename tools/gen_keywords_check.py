"""Generate docs/KEYWORDS_CHECK.md from FEATURE_SPECS and Night_Watch_Rule_Language.md."""

from __future__ import annotations

import re
from pathlib import Path

from nightwatch.rules.keywords import FEATURE_SPECS


def _extract_spec_table() -> dict[str, str]:
    md = Path("docs/Night_Watch_Rule_Language.md").read_text(encoding="utf-8")
    # Extract rows from the Features section (between #### **Features** and #### **Outcome words**)
    start = md.index("#### **Features**")
    end = md.index("#### **Outcome words**")
    section = md[start:end]

    rows: dict[str, str] = {}
    for line in section.splitlines():
        if line.startswith("|f."):
            parts = [p.strip() for p in line.strip("|").split("|")]
            if len(parts) >= 2:
                kw, meaning = parts[0], parts[1]
                meaning = re.sub(r"<br>", " ", meaning)
                rows[kw] = meaning
    return rows


def main() -> None:
    spec_rows = _extract_spec_table()
    lines = [
        "# Keywords Check (RL §2 Features)",
        "",
        f"Total expanded features in `FEATURE_SPECS`: **{len(FEATURE_SPECS)}**.",
        "",
        "| Feature | Types | Key | Window | IncCurr | Filter | Agg | ValueField | Default | Original Spec Text |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, spec in FEATURE_SPECS.items():
        # Match either exact name or templated name
        orig = spec_rows.get(name)
        if orig is None:
            for tmpl, text in spec_rows.items():
                if "{N}" in tmpl:
                    prefix, suffix = tmpl.split("{N}")
                    if name.startswith(prefix) and name.endswith(suffix):
                        orig = f"[{tmpl}] {text}"
                        break
        if orig is None:
            orig = "FLAG: NOT FOUND IN SPEC"

        types_str = ", ".join(spec["types"])
        win_str = str(spec["window_min"]) if spec["window_min"] is not None else "None"
        filt_str = str(spec["filter"]) if spec["filter"] is not None else "None"
        vf_str = str(spec["value_field"]) if spec["value_field"] is not None else "None"
        def_str = str(spec["default"]) if spec["default"] is not None else "None"

        lines.append(
            f"| `{name}` | {types_str} | `{spec['key']}` | {win_str} | {spec['include_current']} "
            f"| `{filt_str}` | `{spec['agg']}` | `{vf_str}` | {def_str} | {orig} |"
        )

    Path("docs/KEYWORDS_CHECK.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote docs/KEYWORDS_CHECK.md with {len(FEATURE_SPECS)} features.")


if __name__ == "__main__":
    main()
