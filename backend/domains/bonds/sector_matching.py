"""Pure industry-to-board matching policy for convertible-bond stock links."""
from __future__ import annotations


SECTOR_ALIASES = {
    "货币金融服务": "银行",
    "资本市场服务": "证券",
    "保险业": "保险",
    "其他金融业": "多元金融",
    "软件和信息技术服务业": "软件开发",
}


def longest_common_substring_length(left: str, right: str) -> int:
    """Return the longest shared contiguous substring of at least two characters."""
    return max(
        (
            end - start
            for start in range(len(left))
            for end in range(start + 2, len(left) + 1)
            if left[start:end] in right
        ),
        default=0,
    )


def match_sector(industry: str, board_names) -> str | None:
    """Map a CSRC/F10 industry label to an available EastMoney board name."""
    if not industry or industry == "未知":
        return None
    names = list(board_names)
    part = industry.split("-")[-1]
    alias = SECTOR_ALIASES.get(part)
    if alias:
        return alias if alias in names else None
    candidates = [name for name in names if name in industry or name in part]
    if candidates:
        return max(candidates, key=len)
    score, best = 0, None
    for name in names:
        current = longest_common_substring_length(name, part)
        if current > score:
            score, best = current, name
    return best if score >= 2 else None


__all__ = [
    "SECTOR_ALIASES", "longest_common_substring_length", "match_sector",
]
