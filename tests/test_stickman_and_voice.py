from pathlib import Path
from PIL import Image, ImageDraw

from app.settings import Settings
from app.story import (
    _draw_character,
    _draw_speech_bubble,
    _font,
    create_cover_image,
    create_scene_cards,
    draw_action_scene,
    generate_script,
    render_story,
)


def test_draw_action_scene_all_actions():
    img = Image.new("RGB", (720, 1280), (15, 23, 42))
    draw = ImageDraw.Draw(img)
    actions = ["explore", "craft", "campfire", "danger", "survive", "triumph"]
    for act in actions:
        draw_action_scene(draw, act, 360, 950, 1.0, 720, 1280, phase=0.0)
        draw_action_scene(draw, act, 360, 950, 1.0, 720, 1280, phase=0.5)
    assert img.size == (720, 1280)


def test_draw_character_all_poses():
    img = Image.new("RGB", (800, 1000), (20, 25, 35))
    draw = ImageDraw.Draw(img)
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
            phase=0.5,
        )
    assert img.size == (800, 1000)


def test_animated_scene_cards_generation(tmp_path: Path):
    story = {
        "title": "Анимация человечков",
        "hook": "Живая анимация.",
        "description": "Shorts.",
        "hashtags": ["#анимация"],
        "disclosure": "AI.",
        "scenes": [
            {"narration": "Человечек идет по лесу.", "on_screen_text": "Идет по лесу", "visual_prompt": "Лес", "action": "explore"},
            {"narration": "Человечек рубит дерево.", "on_screen_text": "Рубит дерево", "visual_prompt": "Дерево", "action": "craft"},
        ],
    }
    cards = create_scene_cards(story, tmp_path, 360, scene_lengths=[1.0, 1.0], fps=15)
    assert len(cards) == 2
    for card in cards:
        assert card.is_file()
        mp4 = card.with_suffix(".mp4")
        assert mp4.is_file()
        assert mp4.stat().st_size > 1000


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


def test_survival_story_generation_and_cards(tmp_path: Path):
    settings = Settings(
        data_dir=tmp_path, whisper_model="base", whisper_device="cpu", whisper_compute_type="int8",
        whisper_cpu_threads=2, ffmpeg_threads=2, max_source_minutes=1, max_source_mb=10,
        local_llm_url="", local_llm_model="qwen2.5:3b", local_llm_api_key="",
        cloud_llm_url="", cloud_llm_model="", cloud_llm_api_key="", llm_mode="auto",
        max_workers=1, ytdlp_cookies_file="", ytdlp_proxy="", ytdlp_impersonate="chrome", ytdlp_force_ipv4=False, piper_voice_model="", piper_speaker="",
    )

    story = generate_script({
        "topic": "Выживание в глухой тайге один против волков",
        "story_kind": "fictional",
        "language": "ru",
        "duration_seconds": 45,
        "visual_style": "stickman",
    }, settings, lambda _: None)

    assert "выживан" in story["title"].lower() or "тайг" in story["title"].lower()
    assert any("шалаш" in sc["narration"] or "укрыти" in sc["narration"] for sc in story["scenes"])
    assert any(sc.get("action") == "campfire" for sc in story["scenes"])

    cards = create_scene_cards(story, tmp_path, 720)
    assert len(cards) >= 6
    for card in cards:
        assert card.is_file()
        assert card.stat().st_size > 1000

    cover = create_cover_image(story, tmp_path, 720)
    assert cover.is_file()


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
            {"narration": "Первая сцена живого ролика.", "on_screen_text": "Живой ролик", "visual_prompt": "B-roll", "action": "explore"},
            {"narration": "Вторая сцена на фоне видео.", "on_screen_text": "Второй момент", "visual_prompt": "B-roll", "action": "craft"},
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
    assert any("-stream_loop" in cmd for cmd in commands)
