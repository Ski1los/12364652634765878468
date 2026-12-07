from pathlib import Path
from fastapi.testclient import TestClient

from app.main import app
from app.jobs import JobManager
from app.settings import Settings
from app.story import synthesize_narration, generate_script


def _test_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path, whisper_model="base", whisper_device="cpu", whisper_compute_type="int8",
        whisper_cpu_threads=2, ffmpeg_threads=2, max_source_minutes=10, max_source_mb=10,
        local_llm_url="", local_llm_model="qwen2.5:3b", local_llm_api_key="",
        cloud_llm_url="", cloud_llm_model="", cloud_llm_api_key="", llm_mode="auto",
        max_workers=1, ytdlp_cookies_file="", ytdlp_proxy="", ytdlp_impersonate="chrome", ytdlp_force_ipv4=False,
        piper_voice_model="/nonexistent/model.onnx", piper_speaker="",
    )


def test_piper_fallback_does_not_crash_when_model_missing(monkeypatch, tmp_path):
    settings = _test_settings(tmp_path)
    output_wav = tmp_path / "narration.wav"
    logs = []

    # Mock both piper and espeak binaries
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name in ("piper", "espeak-ng", "espeak") else None)

    def fake_command(command, log, **_kwargs):
        logs.append(" ".join(command))
        output_wav.write_bytes(b"x" * 1000)

    monkeypatch.setattr("app.story.run_command", fake_command)
    engine = synthesize_narration("Привет мир тестовая строка", "ru", output_wav, settings, logs.append)
    assert output_wav.is_file()
    assert "eSpeak NG" in engine
    assert any("не найден" in log for log in logs)


def test_llm_fallback_does_not_crash_when_llm_fails(monkeypatch, tmp_path):
    settings = Settings(
        data_dir=tmp_path, whisper_model="base", whisper_device="cpu", whisper_compute_type="int8",
        whisper_cpu_threads=2, ffmpeg_threads=2, max_source_minutes=10, max_source_mb=10,
        local_llm_url="http://broken-ollama:11434/v1", local_llm_model="qwen2.5:3b", local_llm_api_key="",
        cloud_llm_url="", cloud_llm_model="", cloud_llm_api_key="", llm_mode="auto",
        max_workers=1, ytdlp_cookies_file="", ytdlp_proxy="", ytdlp_impersonate="chrome", ytdlp_force_ipv4=False,
        piper_voice_model="", piper_speaker="",
    )

    def broken_chat(*args, **kwargs):
        raise ConnectionError("Ollama is not running")

    monkeypatch.setattr("app.story.chat_completion", broken_chat)
    logs = []
    job = {
        "topic": "История о старой библиотеке",
        "story_kind": "fictional",
        "language": "ru",
        "duration_seconds": 45,
        "visual_style": "cinematic",
    }
    script = generate_script(job, settings, logs.append)
    assert script["script_engine"] == "Локальный сценарный шаблон (без LLM)"
    assert len(script["scenes"]) >= 4
    assert any("недоступна или вернула ошибку" in log for log in logs)


def test_library_and_delete_clip(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "runtime"))
    with TestClient(app) as client:
        import app.main as main_mod
        manager: JobManager = main_mod.manager

        # Insert a completed story job
        job_id = "test-story-job"
        out_dir = manager.settings.jobs_dir / job_id / "output"
        out_dir.mkdir(parents=True)
        (out_dir / "story-reel.mp4").write_bytes(b"x" * 2000)
        (out_dir / "cover.png").write_bytes(b"img")
        manager._jobs[job_id] = {
            "id": job_id, "kind": "story", "status": "completed", "created_at": "2026-11-16T12:00:00Z",
            "story": {
                "title": "Тестовый Story Reel", "hook": "Хук", "description": "Описание",
                "video": "story-reel.mp4", "thumbnail": "cover.png", "duration": 45.0,
            },
        }

        # Insert a completed clip job with 2 clips
        clip_job_id = "test-clip-job"
        clip_out = manager.settings.jobs_dir / clip_job_id / "output"
        clip_out.mkdir(parents=True)
        (clip_out / "clip-01.mp4").write_bytes(b"c1" * 500)
        (clip_out / "clip-02.mp4").write_bytes(b"c2" * 500)
        manager._jobs[clip_job_id] = {
            "id": clip_job_id, "kind": "clip", "status": "completed", "created_at": "2026-11-16T12:05:00Z",
            "clips": [
                {"title": "Клип 1", "video": "clip-01.mp4", "subtitles": "clip-01.srt", "duration": 22.0, "start": 10.0, "end": 32.0},
                {"title": "Клип 2", "video": "clip-02.mp4", "subtitles": "clip-02.srt", "duration": 18.0, "start": 40.0, "end": 58.0},
            ],
        }

        # Check library API
        lib_resp = client.get("/api/library")
        assert lib_resp.status_code == 200
        lib = lib_resp.json()
        assert lib["total_count"] == 3  # 1 story + 2 clips
        assert lib["total_bytes"] > 0

        # Delete clip 1
        del_resp = client.delete(f"/api/jobs/{clip_job_id}/clips/1")
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] is True
        assert not (clip_out / "clip-01.mp4").exists()

        # Check library again: now 2 items
        lib2 = client.get("/api/library").json()
        assert lib2["total_count"] == 2


def test_recut_clip_endpoint(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "runtime"))
    with TestClient(app) as client:
        import app.main as main_mod
        manager: JobManager = main_mod.manager

        job_id = "recut-test-job"
        job_dir = manager.settings.jobs_dir / job_id
        source_dir = job_dir / "source"
        out_dir = job_dir / "output"
        source_dir.mkdir(parents=True)
        out_dir.mkdir(parents=True)
        (source_dir / "video.mp4").write_bytes(b"source_data")
        (out_dir / "clip-01.mp4").write_bytes(b"old_clip_data")
        (job_dir / "transcript.json").write_text('{"words": [{"start": 10.0, "end": 12.0, "text": "тест"}]}', encoding="utf-8")

        manager._jobs[job_id] = {
            "id": job_id, "kind": "clip", "status": "completed", "created_at": "2026-11-16T12:00:00Z",
            "render_height": 720,
            "clips": [
                {"title": "Момент 1", "video": "clip-01.mp4", "subtitles": "clip-01.srt", "duration": 20.0, "start": 10.0, "end": 30.0},
            ],
        }

        def fake_render_clip(source, candidate, all_words, clip_number, output_dir, height, settings, log, **kwargs):
            (output_dir / f"clip-{clip_number:02}.mp4").write_bytes(b"new_clip_data")
            return {
                "title": candidate.title,
                "start": candidate.start,
                "end": candidate.end,
                "duration": round(candidate.end - candidate.start, 2),
                "video": f"clip-{clip_number:02}.mp4",
                "subtitles": f"clip-{clip_number:02}.srt",
            }

        monkeypatch.setattr("app.jobs.render_clip", fake_render_clip)

        resp = client.post(
            f"/api/jobs/{job_id}/recut",
            json={"clip_index": 1, "start": 12.0, "end": 35.0, "render_height": 720, "subtitles": True},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["start"] == 12.0
        assert data["end"] == 35.0
        assert data["duration"] == 23.0
        assert (out_dir / "clip-01.mp4").read_bytes() == b"new_clip_data"

        # Check job in manager is updated
        updated_job = manager.get(job_id)
        assert updated_job["clips"][0]["start"] == 12.0
        assert updated_job["clips"][0]["end"] == 35.0
