"""Indian mobile numbers in one form, so the same number always matches."""


def india_mobile(phone: str | None) -> str | None:
    """+919999999999, or None when it is not an Indian mobile number.

    Takes what people type ("98765 43210", "098765-43210", "+91 98765 43210")
    and what the identity provider puts in tokens ("919876543210").
    """
    digits = "".join(ch for ch in phone or "" if ch.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return f"+91{digits}" if len(digits) == 10 and digits[0] in "6789" else None
