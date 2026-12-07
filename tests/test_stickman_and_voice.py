from pathlib import Path
from PIL import Image, ImageDraw

from app.settings import Settings
from app.story import (
    _draw_character,
    _draw_speech_bubble,
    _font,
    create_cover_image,
    create_scene_cards,
    render_story,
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
            assert img.size[1] >= 720

    cover = create_cover_image(story, tmp_path, 720)
    assert cover.is_file()
    assert cover.stat().st_size > 1000


def test_render_story_supports_live_broll_video(monkeypatch, tmp_path: Path):
    broll_dir = tmp_path / "broll"
    broll_dir.mkdir()
    fake_broll = broll_dir / "gameplay.mp4"
    fake_broll.write_bytes(b"dummy video data")

    story = {
        "title": "Тестовая живая история",
        "hook": "Живой видеоряд.",
        "description": "AI-assisted.",
        "hashtags": ["#живое"],
        "disclosure": "Вымышленная история.",
        "scenes": [
            {"narration": "Первая сцена живого ролика.", "on_screen_text": "Живой ролик", "visual_prompt": "B-roll"},
            {"narration": "Вторая сцена на фоне видео.", "on_screen_text": "Второй момент", "visual_prompt": "B-roll"},
        ],
    }
    settings = Settings(
        data_dir=tmp_path, whisper_model="base", whisper_device="cpu", whisper_compute_type="int8",
        whisper_cpu_threads=2, ffmpeg_threads=2, max_source_minutes=1, max_source_mb=10,
        local_llm_url="", local_llm_model="qwen2.5:3b", local_llm_api_key="",
        cloud_llm_url="", cloud_llm_model="", cloud_llm_api_key="", llm_mode="auto",
        max_workers=1, ytdlp_cookies_file="", ytdlp_proxy="", ytdlp_impersonate="chrome", ytdlp_force_ipv4=False, piper_voice_model="", piper_speaker="",
    )

    commands = []

    def fake_speech(text, language, output, _settings, _log):
        output.write_bytes(b"voice")
        return "Edge Neural (ru-RU-DmitryNeural)"

    def fake_command(command, _log, **_kwargs):
        commands.append(command)
        Path(command[-1]).write_bytes(b"x" * 2048)

    monkeypatch.setattr("app.story.synthesize_narration", fake_speech)
    monkeypatch.setattr("app.story.probe_duration", lambda *_: 15.0)
    monkeypatch.setattr("app.story.run_command", fake_command)

    res = render_story(story, {"render_height": 720, "language": "ru"}, settings, tmp_path / "story", lambda _: None)
    assert res["video"] == "story-reel.mp4"
    assert res["voice_engine"] == "Edge Neural (ru-RU-DmitryNeural)"
    # Ensure -stream_loop was used with broll video!
    assert any("-stream_loop" in cmd for cmd in commands)
