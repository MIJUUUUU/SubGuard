"""Read and append to AGENTS.md tables. Shared by the offline replay and the agent's file guard."""
import difflib
import re

SECTION = re.compile(r"^## (\d+)\.")
SEPARATOR = re.compile(r"^:?-{3,}:?$")
AGENT_APPENDABLE = {4, 5, 6}  # AGENTS.md §8.2: the agent may only add rows to §4, §5 and §6


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _section_of(lines: list[str]) -> list[int | None]:
    """Section number for every line; None before the first numbered heading."""
    current, result = None, []
    for line in lines:
        match = SECTION.match(line)
        if match:
            current = int(match.group(1))
        elif line.startswith("#"):
            current = None if line.startswith("## ") or line.startswith("### ") else current
        result.append(current)
    return result


def table_rows(text: str, section: int) -> list[list[str]]:
    """Data rows of every table in a section, without header and separator rows."""
    lines = text.splitlines()
    owner = _section_of(lines)
    rows = []
    for index, line in enumerate(lines):
        if owner[index] != section or not line.lstrip().startswith("|"):
            continue
        cells = _cells(line)
        if all(SEPARATOR.match(cell) for cell in cells):
            continue
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if following.lstrip().startswith("|") and all(SEPARATOR.match(c) for c in _cells(following)):
            continue  # header row
        rows.append(cells)
    return rows


def append_row(text: str, section: int, row: str) -> str:
    """Insert a row directly under the last table row of a section, so the table stays one table."""
    row = row.rstrip("\n")
    lines = text.splitlines(keepends=True)
    if any(line.rstrip("\n") == row for line in lines):
        return text
    owner = _section_of([line.rstrip("\n") for line in lines])
    last = max((i for i, line in enumerate(lines) if owner[i] == section and line.lstrip().startswith("|")), default=None)
    if last is None:
        raise ValueError(f"AGENTS.md §{section} has no table")
    lines.insert(last + 1, row + "\n")
    return "".join(lines)


def _value(raw: str):
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    try:
        return float(raw) if "." in raw else int(raw)
    except ValueError:
        return raw


def preferences(text: str) -> dict:
    """§3 judgement parameters, typed."""
    return {cells[0].strip("`"): _value(cells[1]) for cells in table_rows(text, 3) if cells[0].startswith("`")}


def goals(text: str) -> dict[str, dict]:
    """§2 goals by ID: name, target amount or count, and whether it is an upper (이하/유지) or lower (이상) bound."""
    result = {}
    for cells in table_rows(text, 2):
        if len(cells) < 4 or not cells[0].startswith("G"):
            continue
        target_text = cells[3].strip("*").strip()
        number = re.search(r"[\d,]+", target_text)
        bound = "min" if "이상" in target_text else "max" if ("이하" in target_text or "유지" in target_text) else None
        result[cells[0]] = {"name": cells[1], "target_text": target_text, "bound": bound,
                            "target": int(number.group().replace(",", "")) if number and bound else None}
    return result


def protected_services(text: str) -> dict[str, dict]:
    """§4 services by name: whether they are marked essential (필수) and why they are kept."""
    return {cells[0].strip("*").strip(): {"essential": "필수" in cells[2], "reason": cells[1].strip("*").strip()}
            for cells in table_rows(text, 4)}


def declined_services(text: str) -> set[str]:
    """§5 services whose proposals the user rejected."""
    return {cells[1].strip("*").strip() for cells in table_rows(text, 5) if len(cells) > 1}


def check_agent_edit(old: str, new: str) -> str | None:
    """Return why an agent edit to AGENTS.md is refused, or None if it only appends rows to §4–§6."""
    old_lines, new_lines = old.splitlines(), new.splitlines()
    owner = _section_of(old_lines)
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag != "insert":
            return "AGENTS.md 기존 줄은 고칠 수 없습니다(§8.3). 사람이 정한 §2 목표·§3 수치는 사용자만 바꿉니다."
        previous = old_lines[i1 - 1] if i1 > 0 else ""
        section = owner[i1 - 1] if i1 > 0 else None
        if section not in AGENT_APPENDABLE:
            return f"AGENTS.md §{section}에는 추가할 수 없습니다. 추가는 §4·§5·§6 표에만 합니다(§8.2)."
        if not previous.lstrip().startswith("|"):
            return "새 줄은 해당 표의 마지막 행 바로 아래에 넣어야 합니다(§8.3)."
        if any(not line.lstrip().startswith("|") for line in new_lines[j1:j2]):
            return "AGENTS.md에는 표 행만 추가할 수 있습니다(§8.3)."
    return None
