"""Length text shared by the exports, the section heights and the assistant."""


def feet_inches(feet: float) -> str:
    """8.0 -> 8'-0"; 8.9583 -> 8'-11 1/2" (to the nearest half inch, the way a drawing prints it)."""
    half_inches = round(feet * 24)
    whole, rest = divmod(half_inches, 24)
    inches, half = divmod(rest, 2)
    return f"{whole}'-{inches}{' 1/2' if half else ''}\""
