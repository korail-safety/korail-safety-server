SECTIONS = ("사건개요", "사고 원인", "당시 조치", "재발 방지 대책", "학습 확인")


def section_headings(sections: list[str | None]) -> list[str | None]:
    numbers: dict[str, int] = {}
    headings = []
    for section in sections:
        # Older storyboards store the previous section name.
        if section == "재발 방지":
            section = "재발 방지 대책"
        if section in SECTIONS:
            number = numbers.setdefault(section, len(numbers) + 1)
            headings.append(f"{number}. {section}")
        else:
            headings.append(None)
    return headings
