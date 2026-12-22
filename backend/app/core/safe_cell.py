"""Text an estimator typed, made safe to put in a spreadsheet cell.

A spreadsheet runs a cell that starts with =, +, - or @ as a formula, so a condition or project named that way would
run when the download is opened. A leading apostrophe keeps it as the text it was."""

_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    """The value as it is, except text that a spreadsheet would run as a formula."""
    if isinstance(value, str) and value.startswith(_FORMULA_STARTS):
        return "'" + value
    return value
