"""In-process background queue and durable job state for a single local instance."""
from __future__ import annotations

import json
import shutil
import threading
import traceback
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .pipeline import Candidate, PipelineError, Word, remove_job_files, render_clip, run_pipeline
from .planner import run_plan_pipeline
from .story import run_story_pipeline
from .settings import Settings
from .storage import read_json, write_json

ACTIVE_STATES = {"queued", "downloading", "transcribing", "selecting", "rendering", "drafting", "narrating", "composing", "planning"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class JobManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._executor = ThreadPoolExecutor(max_workers=settings.max_workers, thread_name_prefix="clipper")
        self._load_existing()

    def _job_path(self, job_id: str) -> Path:
        return self.settings.jobs_dir / job_id / "job.json"

    def _save(self, job: dict[str, Any]) -> None:
        write_json(self._job_path(job["id"]), job)

    def _load_existing(self) -> None:
        for path in self.settings.jobs_dir.glob("*/job.json"):
            item = read_json(path)
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            if item.get("status") in ACTIVE_STATES:
                item["status"] = "failed"
                item["stage"] = "stopped"
                item["error"] = "Сервер был перезапущен во время обработки. Создайте задачу ещё раз."
                item.setdefault("logs", []).append({"at": now(), "message": item["error"]})
                item["updated_at"] = now()
                self._save(item)
            self._jobs[item["id"]] = item

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "kind": "clip",
            "source_url": payload["source_url"],
            "clip_count": payload["clip_count"],
            "min_seconds": payload["min_seconds"],
            "max_seconds": payload["max_seconds"],
            "render_height": payload["render_height"],
            "add_sfx": payload.get("add_sfx", False),
            "cloud_processing_allowed": payload.get("cloud_processing_allowed", False),
            "status": "queued",
            "stage": "queued",
            "progress": 0,
            "error": None,
            "clips": [],
            "logs": [{"at": now(), "message": "Задача добавлена в локальную очередь."}],
            "created_at": now(),
            "updated_at": now(),
        }
        with self._lock:
            self._jobs[job_id] = job
            self._save(job)
        self._executor.submit(self._work, job_id)
        return self.public_job(job)

    def create_story(self, payload: dict[str, Any]) -> dict[str, Any]:
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "kind": "story",
            "topic": payload["topic"],
            "story_kind": payload["story_kind"],
            "language": payload["language"],
            "duration_seconds": payload["duration_seconds"],
            "visual_style": payload["visual_style"],
            "render_height": payload["render_height"],
            "background_music": payload.get("background_music", "lofi"),
            "cloud_processing_allowed": payload.get("cloud_processing_allowed", False),
            "status": "queued",
            "stage": "queued",
            "progress": 0,
            "error": None,
            "story": None,
            "logs": [{"at": now(), "message": "Story Reel добавлен в локальную очередь."}],
            "created_at": now(),
            "updated_at": now(),
        }
        with self._lock:
            self._jobs[job_id] = job
            self._save(job)
        self._executor.submit(self._work, job_id)
        return self.public_job(job)

    def create_plan(self, payload: dict[str, Any]) -> dict[str, Any]:
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "kind": "plan",
            "niche": payload["niche"],
            "audience": payload["audience"],
            "content_focus": payload["content_focus"],
            "platforms": payload["platforms"],
            "plan_days": payload["plan_days"],
            "language": payload["language"],
            "cloud_processing_allowed": payload.get("cloud_processing_allowed", False),
            "status": "queued",
            "stage": "queued",
            "progress": 0,
            "error": None,
            "plan": None,
            "logs": [{"at": now(), "message": "Контент-план добавлен в локальную очередь."}],
            "created_at": now(),
            "updated_at": now(),
        }
        with self._lock:
            self._jobs[job_id] = job
            self._save(job)
        self._executor.submit(self._work, job_id)
        return self.public_job(job)

    def retry(self, job_id: str) -> dict[str, Any] | None:
        """Requeue a failed task after changing downloader/LLM configuration."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.get("status") != "failed":
                return None
            job_dir = self.settings.jobs_dir / job_id
            # Keep the durable job id and parameters, discard partial media/output only.
            for name in ("source", "output"):
                shutil.rmtree(job_dir / name, ignore_errors=True)
            for name in ("transcript.txt", "transcript.json", "story-script.json", "creator-plan.json"):
                (job_dir / name).unlink(missing_ok=True)
            job.update({"status": "queued", "stage": "queued", "progress": 0, "error": None})
            if job.get("kind") == "clip":
                job["clips"] = []
            elif job.get("kind") == "story":
                job["story"] = None
            elif job.get("kind") == "plan":
                job["plan"] = None
            job.setdefault("logs", []).append({"at": now(), "message": "Задача перезапущена после изменения конфигурации."})
            job["logs"] = job["logs"][-120:]
            job["updated_at"] = now()
            self._save(job)
            snapshot = self.public_job(job)
        self._executor.submit(self._work, job_id)
        return snapshot

    def _update(self, job_id: str, **changes: Any) -> None:
        with self._lock:
            job = self._jobs[job_id]
            job.update(changes)
            job["updated_at"] = now()
            self._save(job)

    def _log(self, job_id: str, message: str) -> None:
        with self._lock:
            job = self._jobs[job_id]
            job.setdefault("logs", []).append({"at": now(), "message": message[-1600:]})
            # Keep state files small while retaining enough diagnostics for one job.
            job["logs"] = job["logs"][-120:]
            job["updated_at"] = now()
            self._save(job)

    def _set_stage(self, job_id: str, stage: str, progress: int) -> None:
        self._update(job_id, status=stage, stage=stage, progress=progress)

    def _work(self, job_id: str) -> None:
        def log(message: str) -> None:
            # Pipeline milestones determine progress; it is deliberately not fake per-frame progress.
            lower = message.lower()
            if "загружаю источник" in lower:
                self._set_stage(job_id, "downloading", 10)
            elif "распознаю речь" in lower:
                self._set_stage(job_id, "transcribing", 35)
            elif "ищу потенциально" in lower or "языковая модель" in lower:
                self._set_stage(job_id, "selecting", 58)
            elif "составляет реалистичный контент-план" in lower:
                self._set_stage(job_id, "planning", 45)
            elif "локальная llm пишет" in lower or "облачная llm пишет" in lower:
                self._set_stage(job_id, "drafting", 22)
            elif "озвучиваю" in lower:
                self._set_stage(job_id, "narrating", 52)
            elif "сторис-карточки" in lower or "вшиваю субтитры" in lower:
                self._set_stage(job_id, "composing", 76)
            elif "рендер " in lower:
                self._set_stage(job_id, "rendering", 72)
            self._log(job_id, message)

        try:
            with self._lock:
                snapshot = dict(self._jobs[job_id])
            if snapshot.get("kind") == "story":
                story = run_story_pipeline(snapshot, self.settings, log)
                self._update(job_id, status="completed", stage="completed", progress=100, story=story, error=None)
            elif snapshot.get("kind") == "plan":
                plan = run_plan_pipeline(snapshot, self.settings, log)
                self._update(job_id, status="completed", stage="completed", progress=100, plan=plan, error=None)
            else:
                clips = run_pipeline(snapshot, self.settings, log)
                self._update(job_id, status="completed", stage="completed", progress=100, clips=clips, error=None)
        except PipelineError as error:
            self._log(job_id, str(error))
            self._update(job_id, status="failed", stage="failed", progress=100, error=str(error))
        except Exception as error:  # Avoid a stuck job and retain traceback only in server logs.
            traceback.print_exc()
            message = f"Непредвиденная ошибка обработки: {error}"
            self._log(job_id, message)
            self._update(job_id, status="failed", stage="failed", progress=100, error=message)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [self.public_job(item) for item in self._jobs.values()]
        return sorted(items, key=lambda item: item["created_at"], reverse=True)

    def public_job(self, job: dict[str, Any]) -> dict[str, Any]:
        result = dict(job)
        result.pop("source_url", None)  # Do not echo potentially private signed URLs to every browser client.
        return result

    def delete(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.get("status") in ACTIVE_STATES:
                return False
            del self._jobs[job_id]
        remove_job_files(self.settings.jobs_dir / job_id)
        return True

    def file_path(self, job_id: str, filename: str) -> Path | None:
        # `filename` must be a basename and must resolve inside this job's output directory.
        if Path(filename).name != filename:
            return None
        with self._lock:
            job = self._jobs.get(job_id)
        if not job or job.get("status") != "completed":
            return None
        path = (self.settings.jobs_dir / job_id / "output" / filename).resolve()
        output_dir = (self.settings.jobs_dir / job_id / "output").resolve()
        if output_dir not in path.parents or not path.is_file():
            return None
        return path

    def recut_clip(
        self,
        job_id: str,
        clip_index: int,
        start: float,
        end: float,
        render_height: int = 720,
        burn_subtitles: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.get("status") != "completed" or job.get("kind") != "clip":
                raise ValueError("Задача не найдена или не является завершённой нарезкой видео.")
            clips = list(job.get("clips") or [])
            if not 1 <= clip_index <= len(clips):
                raise ValueError(f"Некорректный номер клипа: {clip_index}.")

        job_dir = self.settings.jobs_dir / job_id
        source_dir = job_dir / "source"
        sources = (
            list(source_dir.glob("*.mp4"))
            + list(source_dir.glob("*.mkv"))
            + list(source_dir.glob("*.webm"))
            + list(source_dir.glob("source.*"))
        )
        if not sources:
            raise ValueError("Исходный видеофайл больше не доступен на сервере.")
        source_file = sources[0]

        transcript_file = job_dir / "transcript.json"
        all_words: list[Word] = []
        if transcript_file.is_file():
            try:
                data = json.loads(transcript_file.read_text(encoding="utf-8"))
                all_words = [Word(w["start"], w["end"], w["text"]) for w in data.get("words", [])]
            except Exception:
                pass

        output_dir = job_dir / "output"
        existing_clip = clips[clip_index - 1]
        title = existing_clip.get("title", f"Клип {clip_index}")
        candidate = Candidate(
            start=start,
            end=end,
            score=existing_clip.get("score", 1.0),
            title=title,
            reason="Ручная подгонка границ",
        )

        log = lambda msg: self._log(job_id, f"[Подрезка #{clip_index}] {msg}")
        updated_clip = render_clip(
            source=source_file,
            candidate=candidate,
            all_words=all_words,
            clip_number=clip_index,
            output_dir=output_dir,
            height=render_height,
            settings=self.settings,
            log=log,
            burn_subtitles=burn_subtitles,
        )

        with self._lock:
            clips[clip_index - 1] = updated_clip
            job["clips"] = clips
            job["updated_at"] = now()
            self._save(job)
            write_json(output_dir / "clips.json", clips)
            return updated_clip

    def delete_clip(self, job_id: str, clip_index: int) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.get("status") != "completed" or job.get("kind") != "clip":
                return False
            clips = list(job.get("clips") or [])
            if not 1 <= clip_index <= len(clips):
                return False
            target_clip = clips.pop(clip_index - 1)
            job["clips"] = clips
            job["updated_at"] = now()
            self._save(job)

        output_dir = self.settings.jobs_dir / job_id / "output"
        for key in ("video", "subtitles", "thumbnail"):
            fname = target_clip.get(key)
            if fname:
                (output_dir / fname).unlink(missing_ok=True)
                (output_dir / Path(fname).with_suffix(".ass").name).unlink(missing_ok=True)
        write_json(output_dir / "clips.json", clips)
        return True

    def list_library(self) -> dict[str, Any]:
        with self._lock:
            completed_jobs = [dict(j) for j in self._jobs.values() if j.get("status") == "completed"]

        items: list[dict[str, Any]] = []
        total_bytes = 0

        for job in completed_jobs:
            jid = job["id"]
            created = job.get("created_at")
            output_dir = self.settings.jobs_dir / jid / "output"

            if job.get("kind") == "story" and job.get("story"):
                s = job["story"]
                vid = s.get("video")
                size = (output_dir / vid).stat().st_size if vid and (output_dir / vid).is_file() else 0
                total_bytes += size
                items.append({
                    "id": f"{jid}-story",
                    "job_id": jid,
                    "kind": "story",
                    "title": s.get("title", "Story Reel"),
                    "hook": s.get("hook", ""),
                    "description": s.get("description", ""),
                    "duration": s.get("duration", 0),
                    "created_at": created,
                    "video": vid,
                    "thumbnail": s.get("thumbnail"),
                    "subtitles": s.get("subtitles"),
                    "audio": s.get("audio"),
                    "content_pack": s.get("content_pack"),
                    "hashtags": s.get("hashtags", []),
                    "file_size": size,
                })
            elif job.get("kind") == "clip" and job.get("clips"):
                for idx, c in enumerate(job["clips"], start=1):
                    vid = c.get("video")
                    size = (output_dir / vid).stat().st_size if vid and (output_dir / vid).is_file() else 0
                    total_bytes += size
                    items.append({
                        "id": f"{jid}-clip-{idx}",
                        "job_id": jid,
                        "clip_index": idx,
                        "kind": "clip",
                        "title": c.get("title", f"Клип {idx}"),
                        "reason": c.get("reason", ""),
                        "duration": c.get("duration", 0),
                        "start": c.get("start", 0),
                        "end": c.get("end", 0),
                        "created_at": created,
                        "video": vid,
                        "thumbnail": c.get("thumbnail"),
                        "subtitles": c.get("subtitles"),
                        "file_size": size,
                    })
            elif job.get("kind") == "plan" and job.get("plan"):
                p = job["plan"]
                f = p.get("file")
                size = (output_dir / f).stat().st_size if f and (output_dir / f).is_file() else 0
                total_bytes += size
                items.append({
                    "id": f"{jid}-plan",
                    "job_id": jid,
                    "kind": "plan",
                    "title": p.get("positioning", "Контент-план"),
                    "plan_days": p.get("plan_days", 7),
                    "created_at": created,
                    "file": f,
                    "file_size": size,
                })

        items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        return {
            "items": items,
            "total_count": len(items),
            "total_bytes": total_bytes,
            "total_mb": round(total_bytes / (1024 * 1024), 1),
        }

    def archive_path(self, job_id: str) -> Path | None:
        """Build a compact creator kit without exposing sources or internal job state."""
        with self._lock:
            job = self._jobs.get(job_id)
        if not job or job.get("status") != "completed":
            return None
        output_dir = (self.settings.jobs_dir / job_id / "output").resolve()
        if not output_dir.is_dir():
            return None
        archive = output_dir / "download-all.zip"
        allowed = {".mp4", ".srt", ".wav", ".txt", ".md", ".png", ".jpg", ".json"}
        try:
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
                for candidate in sorted(output_dir.rglob("*")):
                    if not candidate.is_file() or candidate == archive or candidate.suffix.lower() not in allowed:
                        continue
                    # Skip low-level scene caches: the export should be ready to publish, not huge.
                    if "scenes" in candidate.parts or candidate.name in {"visuals.mp4", "story.ass", "scenes.txt"}:
                        continue
                    bundle.write(candidate, candidate.relative_to(output_dir))
        except OSError:
            return None
        return archive if archive.is_file() else None
