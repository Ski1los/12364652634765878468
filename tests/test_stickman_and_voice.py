from pathlib import Path
from PIL import Image, ImageDraw

from app.story import (
    _draw_character,
    _draw_speech_bubble,
    _font,
    create_cover_image,
    create_scene_cards,
)


def test_draw_character_all_poses():
    img = Image.new("RGB", (800, 1000), (20, 25, 35))
    draw = ImageDraw.Draw(img)
    # Test all 4 emotional poses: 0=Wave, 1=Thinking, 2=Shocked, 3=Celebrating
    for pose in range(4):
        _draw_character(
            draw=draw,
            cx=400,
            cy=800,
            scale=1.2,
            pose_idx=pose,
            accent="#38bdf8",
            pale="#94a3b8",
            dark="#0f172a",
        )
    assert img.size == (800, 1000)


def test_draw_speech_bubble():
    img = Image.new("RGB", (800, 1000), (20, 25, 35))
    draw = ImageDraw.Draw(img)
    font = _font(24, bold=True)
    _draw_speech_bubble(
        draw=draw,
        bbox=(100, 100, 700, 400),
        text="Привет! Это тестовая реплика человечка.",
        font=font,
        pointer_pos=(400, 500),
    )
    assert img.size == (800, 1000)


def test_scene_cards_and_cover_include_animated_character(tmp_path: Path):
    story = {
        "title": "Тайна старого маяка",
        "hook": "Свет зажёгся сам по себе.",
        "description": "Анимированная история.",
        "hashtags": ["#shorts", "#doodle"],
        "disclosure": "Вымышленная история.",
        "scenes": [
            {"narration": "Смотритель давно ушёл, но луч внезапно рассёк туман.", "on_screen_text": "Луч в тумане!", "visual_prompt": "Старый маяк в ночи"},
            {"narration": "Кто мог запустить механизм, если дверь была заперта?", "on_screen_text": "Кто внутри?", "visual_prompt": "Ржавый замок на двери"},
            {"narration": "За дверью послышался странный гул!", "on_screen_text": "Странный гул!", "visual_prompt": "Тёмная винтовая лестница"},
            {"narration": "Оказалось, это был забытый автопилот столетней давности.", "on_screen_text": "Забытый механизм!", "visual_prompt": "Золотистый механизм"},
        ],
    }

    cards = create_scene_cards(story, tmp_path, 720)
    assert len(cards) == 4
    for card in cards:
        assert card.is_file()
        assert card.stat().st_size > 1000
        with Image.open(card) as img:
            assert img.size[1] >= 720  # check height

    cover = create_cover_image(story, tmp_path, 720)
    assert cover.is_file()
    assert cover.stat().st_size > 1000
