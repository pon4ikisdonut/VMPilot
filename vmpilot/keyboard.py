"""Type host text through the guest's PS/2 keyboard without a guest agent."""

SHIFT, CTRL = 0x2A, 0x1D
ENTER, TAB, SPACE = 0x1C, 0x0F, 0x39


def layout(rows):
    table = {" ": (SPACE,), "\n": (ENTER,), "\t": (TAB,)}
    for start, plain, shifted in rows:
        for i, (lower, upper) in enumerate(zip(plain, shifted, strict=True)):
            table[lower] = (start + i,)
            table[upper] = (SHIFT, start + i)
    return table


US = layout(
    [
        (0x02, "1234567890-=", "!@#$%^&*()_+"),
        (0x10, "qwertyuiop[]", "QWERTYUIOP{}"),
        (0x1E, "asdfghjkl;'\x60", 'ASDFGHJKL:"~'),
        (0x2B, "\\zxcvbnm,./", "|ZXCVBNM<>?"),
    ]
)
RU = layout(
    [
        (0x02, "1234567890-=", '!"№;%:?*()_+'),
        (0x10, "йцукенгшщзхъ", "ЙЦУКЕНГШЩЗХЪ"),
        (0x1E, "фывапролджэё", "ФЫВАПРОЛДЖЭЁ"),
        (0x2B, "\\ячсмитьбю.", "/ЯЧСМИТЬБЮ,"),
    ]
)


def plan(value, russian=False, linux=False, caps=False):
    """Validate the entire string before sending its first keystroke."""
    table = RU if russian else US
    for char in value:
        if char in table:
            yield table[char.swapcase() if caps and char.isalpha() else char]
        elif linux and not russian and char.isprintable():
            # GTK/IBus Unicode input, terminated with Space rather than Enter.
            yield CTRL, SHIFT, US["u"][0]
            for digit in format(ord(char), "x"):
                yield (US[digit][0],)
            yield (SPACE,)
        else:
            raise ValueError(f"U+{ord(char):04X}")


def send_chord(inputs, chord):
    for key in chord[:-1]:
        inputs.key_press(key)
    try:
        inputs.key_press_and_release(chord[-1])
    finally:
        for key in reversed(chord[:-1]):
            inputs.key_release(key)
