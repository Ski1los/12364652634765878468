"""Local Story Studio: script, narration and vertical story-reel generation.

The module deliberately creates original fictional/educational-style material and
labels it as AI-assisted. It does not scrape stories, clone voices or impersonate
real people. Everything except the user-selected local models stays on disk.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .errors import PipelineError
from .llm import chat_completion
from .pipeline import Word, ffmpeg_executable, probe_duration, run_command, write_captions
from .settings import Settings
from .storage import write_json

Log = Callable[[str], None]

PALETTES = [
    ("#14213d", "#fca311", "#e5e5e5"),
    ("#2d1b36", "#f063a6", "#f7d9e5"),
    ("#073b4c", "#06d6a0", "#e8faf6"),
    ("#402218", "#ff9f1c", "#fff4df"),
    ("#202c39", "#d9e76c", "#eff4de"),
    ("#1b263b", "#79c2d0", "#e2f5f8"),
]

# Story Reel motion defaults: a slow Ken Burns zoom plus soft crossfades turn the
# scene cards into an actual video instead of a static slideshow.
STORY_FPS = 20
CROSSFADE_SECONDS = 0.6
KEN_BURNS_ZOOM = 0.12
CARD_OVERSAMPLE = 2  # cards are rendered at 2x so the zoom stays sharp and smooth


def _as_text(value: object, limit: int, fallback: str = "") -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit] if text else fallback


def _extract_json(text: str) -> object | None:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", cleaned)
        if not match:
            return None
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return None


def _story_prompt(job: dict[str, Any]) -> str:
    language = "русском языке" if job["language"] == "ru" else f"language {job['language']}"
    kind = {
        "fictional": "захватывающий приключенческий сценарий выживания от первого лица",
        "inspiration": "оригинальный вдохновляющий сценарий",
        "curiosity": "оригинальный развлекательный сценарий",
    }.get(job.get("story_kind"), "захватывающий приключенческий сценарий выживания от первого лица")
    duration = int(job.get("duration_seconds", 60))
    target_words = int(duration * 2.2)
    min_scenes = 6 if duration <= 45 else 8 if duration <= 60 else 10
    words_per_scene = target_words // min_scenes

    return f"""Ты сценарист вирусных коротких видео (YouTube Shorts / TikTok / Reels в жанре динамичной doodle/stickman анимации).
Напиши на {language} {kind}.
Тема: {job['topic']!r}
Целевая длительность видео: РОВНО {duration} секунд.
ВНИМАНИЕ: Суммарно во всех сценах текста озвучки (поле narration) ДОЛЖНО БЫТЬ НЕ МЕНЕЕ {target_words} СЛОВ!

Каждая сцена должна содержать от {max(15, words_per_scene - 5)} до {words_per_scene + 10} слов подробного, интригующего повествования от первого лица (звуки, холод, адреналин, тактика выживания, эмоции), чтобы суммарная озвучка длилась ровно {duration} секунд.

Нужно ровно {min_scenes} сцен с динамичными действиями:
1. explore (разведка местности, холод, осознание опасности)
2. craft (срочная постройка укрытия, рубка веток топором)
3. campfire (разведение костра, борьба за спасительное тепло)
4. danger (ночь, светящиеся глаза волков в темноте, защита факелом)
5. survive (рассвет, отступление хищников, облегчение)
6. triumph (сигнальный дым, вертолет спасателей, триумф воли)

Верни ТОЛЬКО валидный JSON-объект:
{{
 "title":"короткий кликабельный заголовок до 70 символов",
 "titles":["3 варианта заголовка"],
 "hook":"первая интригующая фраза до 110 символов",
 "description":"описание для публикации до 280 символов с пометкой AI-assisted",
 "platform_captions":{{"youtube_shorts":"подпись","tiktok":"подпись","instagram_reels":"подпись"}},
 "hashtags":["#выживание","#тайга","#shorts"],
 "disclosure":"Создано с помощью ИИ; история вымышленная.",
 "scenes":[
   {{"narration":"подробный текст озвучки на {words_per_scene} слов", "on_screen_text":"2–6 слов на экране", "visual_prompt":"описание сцены", "action":"explore"}}
 ]
}}"""


def _local_template_script(job: dict[str, Any], log: Log) -> dict[str, Any]:
    """Build a transparent, offline draft when no LLM is configured.

    This is an editorial template rather than a hidden AI model: it keeps the
    feature operational on a clean modest PC and never transmits the topic.
    """
    topic = _as_text(job.get("topic"), 180, "выживание в тайге")
    is_russian = job.get("language") == "ru"
    duration = int(job.get("duration_seconds", 60))
    target_words = int(duration * (2.2 if is_russian else 2.4))
    is_survival = any(k in topic.lower() for k in [
        "выживан", "лес", "тайг", "остров", "бункер", "апокалипсис", "дикий", "поход", "хищник",
        "survival", "forest", "island", "wilderness", "zombie", "apocalypse", "wild"
    ])
    if is_russian:
        kind = {"fictional": "вымышленная история", "inspiration": "вымышленная вдохновляющая история", "curiosity": "вымышленная лёгкая загадка"}.get(job.get("story_kind"), "вымышленная история")
        if is_survival:
            scenes = [
                {
                    "narration": f"Связь оборвалась, а компас сошел с ума. Я остался один в глухой дикой тайге наедине с ледяным холодом. До ближайшего жилья сорок километров непроходимых болот и бурелома, а до заката оставалось меньше двух часов, и мороз стремительно крепчал.",
                    "on_screen_text": "ОДИН В ДИКОЙ ТАЙГЕ",
                    "visual_prompt": "Густой хвойный лес, разведка местности",
                    "action": "explore",
                },
                {
                    "narration": "Главное правило выживания в мороз — сухое укрытие до темноты. Схватив походный топор, я начал спешно рубить еловые жерди и вязать каркас аварийного шалаша. Плотные слои пахучего лапника закрыли щели от свирепого ветра, сохраняя драгоценное тепло.",
                    "on_screen_text": "ПОСТРОЙКА УКРЫТИЯ",
                    "visual_prompt": "Рубка веток, постройка шалаша",
                    "action": "craft",
                },
                {
                    "narration": "Мороз ударил мгновенно, сковывая дыхание. Дрожащими пальцами я с трудом высек искру из кремня на сухой мох и бересту. Крошечный огонёк зашипел, взметнулся ввысь и превратился в ревущий спасительный костёр, разгоняя зловещую тьму вековых сосен.",
                    "on_screen_text": "СПАСИТЕЛЬНЫЙ ОГОНЬ",
                    "visual_prompt": "Жаркий ночной костер, искры в небо",
                    "action": "campfire",
                },
                {
                    "narration": "В два часа ночи за чертой света хрустнула ветка. В темноте вспыхнули фосфорные глаза волчьей стаи, окружившей стоянку. Сердце заколотилось, но паника — верная гибель. Я выхватил пылающий смоляной факел, закричал во весь голос и шагнул вперед, отгоняя хищников огненной стеной.",
                    "on_screen_text": "ХИЩНИКИ В ТЕМНОТЕ!",
                    "visual_prompt": "Светящиеся глаза в чаще, пылающий факел",
                    "action": "danger",
                },
                {
                    "narration": "Огонь и стойкость спасли лагерь от клыков. Всю долгую ночь я подбрасывал смолистые поленья, не смыкая глаз. И вот, сквозь морозные кроны вековых сосен наконец пробились первые золотистые лучи рассвета — волки отступили в глубь тайги, оставив меня в живых!",
                    "on_screen_text": "ПЕРВЫЙ РАССВЕТ",
                    "visual_prompt": "Утренний туман, тлеющие угли",
                    "action": "survive",
                },
                {
                    "narration": "Собрав последние силы, я бросил в угли сырой мох, подняв к небу высокий столб густого сигнального дыма. Вскоре морозную тишину разорвал долгожданный гул спасательного вертолета. Я выжил назло стихии и победил дикую тайгу!",
                    "on_screen_text": "СИГНАЛ И СПАСЕНИЕ!",
                    "visual_prompt": "Столб дыма, сигнал спасателям",
                    "action": "triumph",
                },
            ]
            if duration >= 60:
                scenes.extend([
                    {
                        "narration": "Этот жестокий поединок с природой доказал: человек сильнее любого мороза и страха, если сохраняет ясный рассудок и железную волю. Главное — никогда не опускать руки, даже когда кажется, что надежды нет.",
                        "on_screen_text": "А ВЫ БЫ ВЫЖИЛИ?",
                        "visual_prompt": "Призыв к диалогу о выживании",
                        "action": "triumph",
                    },
                    {
                        "narration": "Сохраняйте эту историю себе и напишите в комментариях, как бы вы действовали, оказавшись в глухой тайге один на один с дикими зверями. Подписывайтесь, чтобы не пропустить новые испытания!",
                        "on_screen_text": "ПОБЕДА ВОЛИ",
                        "visual_prompt": "Финал истории",
                        "action": "triumph",
                    },
                ])
            title = _as_text(f"{topic}: 24 часа на грани", 70, "Выживание в тайге")
            description = f"Захватывающая история выживания на тему «{topic}». Шалаш, огонь, схватка с ночью и спасение!"
            tags = ["#выживание", "#тайга", "#shorts", "#приключения", "#истории"]
            disclosure = "Оригинальная вымышленная история выживания. Создано с помощью ИИ."
            titles = [title, "Один против дикой природы", "Ночь среди волков: как я выжил"]
            expansions = [
                "Ледяной ветер пронизывал до костей, а мороз сковывал каждое движение.",
                "Снег предательски скрипел под сапогами, напоминая, что до темноты времени почти не осталось.",
                "Каждый удар топора отдавался эхом по спящей тайге, приближая спасение.",
                "Сухие еловые ветви плотно перекрыли доступ свирепому ветру, сохраняя драгоценное тепло.",
                "Спасительные языки пламени жадно поглощали бересту, отбрасывая пляшущие тени на вековые сосны.",
                "В непроглядной темноте за деревьями послышался глухой предупреждающий рык.",
                "Сердце колотилось в бешеном ритме, когда огонь факела встал непреодолимой стеной между мной и стаей.",
                "С первыми золотыми лучами солнца ледяной морок наконец рассеялся, подарив второй шанс на жизнь.",
                "Густой белый дым сигнального костра поднимался ровной стрелой прямо в ясное утреннее небо.",
                "Этот урок дикой природы доказал: человек способен выстоять в любых испытаниях."
            ]
        else:
            scenes = [
                {"narration": f"Однажды вечером герой подумал о теме «{topic}» и заметил маленькую деталь, которую раньше пропускал.", "on_screen_text": "Одна деталь", "visual_prompt": "Тихая абстрактная комната и луч света", "action": "explore"},
                {"narration": "Он не стал искать готовый ответ. Вместо этого он остановился, сделал паузу и задал себе один честный вопрос.", "on_screen_text": "Пауза", "visual_prompt": "Минималистичная карточка с мягкими формами", "action": "craft"},
                {"narration": "Ответ оказался не громким и не идеальным. Но он подсказал следующий спокойный шаг, который можно сделать уже сегодня.", "on_screen_text": "Следующий шаг", "visual_prompt": "Абстрактная дорога к тёплому горизонту", "action": "campfire"},
                {"narration": "Герой записал эту мысль, чтобы не потерять её в привычной спешке. И от этого история неожиданно стала яснее.", "on_screen_text": "Записать мысль", "visual_prompt": "Лист бумаги, свет и графические тени", "action": "danger"},
                {"narration": "Эта короткая история вымышленная, но вопрос остаётся настоящим: какую маленькую деталь вы заметили бы в своей теме?", "on_screen_text": "А что заметили бы вы?", "visual_prompt": "Спокойная финальная карточка с мягким светом", "action": "survive"},
                {"narration": "Иногда перемена начинается не с громкого решения, а с внимательного взгляда на то, что уже рядом.", "on_screen_text": "Внимательный взгляд", "visual_prompt": "Абстрактные круги и тонкая линия", "action": "triumph"},
                {"narration": "Герой улыбнулся и оставил себе время подумать. Никаких обещаний, только следующий аккуратный шаг.", "on_screen_text": "Без спешки", "visual_prompt": "Тёмный фон, акцентная линия и тёплое свечение", "action": "triumph"},
                {"narration": "Если эта вымышленная зарисовка отозвалась, сохраните идею для себя и поделитесь своей версией в комментарии.", "on_screen_text": "Ваша версия", "visual_prompt": "Чистая карточка для мягкого диалога", "action": "triumph"},
            ]
            title = _as_text(f"{topic}: маленький поворот", 70, "Маленький поворот")
            description = f"Оригинальная {kind} на тему «{topic}». Сценарий собран локально по прозрачному шаблону; проверьте его перед публикацией."
            tags = ["#оригинальнаяистория", "#shorts", "#локальныйконтент"]
            disclosure = "Оригинальная вымышленная история. Сценарий собран локально по шаблону; проверьте материал перед публикацией."
            titles = [title, "Одна деталь меняет ход истории", "Маленький шаг без громких обещаний"]
            expansions = [
                "Каждая секунда в диких условиях решает всё. Главное — сохранять ясный разум и не отпускать надежду.",
                "Иногда нужно просто остановиться и прислушаться к тому, что происходит вокруг.",
                "Даже небольшое усилие может переломить ход событий в самый неожиданный момент.",
                "Этот опыт останется ценным уроком на всю жизнь.",
            ]
    else:
        kind = {"fictional": "fictional story", "inspiration": "fictional reflective story", "curiosity": "fictional light mystery"}.get(job.get("story_kind"), "fictional story")
        scenes = [
            {"narration": f"One evening, the main character thought about {topic} and noticed a small detail that had always been there.", "on_screen_text": "One small detail", "visual_prompt": "Quiet abstract room with a beam of light", "action": "explore"},
            {"narration": "Instead of chasing a perfect answer, they paused, took a breath, and wrote down one honest question.", "on_screen_text": "Take a pause", "visual_prompt": "Minimal graphic card with calm shapes", "action": "craft"},
            {"narration": "The answer was not dramatic. It simply pointed to one thoughtful next step that could happen today.", "on_screen_text": "One next step", "visual_prompt": "Abstract path toward a warm horizon", "action": "campfire"},
            {"narration": "They kept that thought on paper, so the rush of an ordinary day would not erase it.", "on_screen_text": "Keep the thought", "visual_prompt": "Paper, light, and editorial shadows", "action": "danger"},
            {"narration": "This short story is fictional, but the question is real: what small detail would you notice in your own life?", "on_screen_text": "What would you notice?", "visual_prompt": "Calm ending card with a soft glow", "action": "survive"},
            {"narration": "Sometimes change begins without a grand announcement. It starts with looking carefully at what is already near.", "on_screen_text": "Look carefully", "visual_prompt": "Abstract circles connected by a fine line", "action": "triumph"},
            {"narration": "The character smiled and gave the idea more time. No promises, just one careful next step.", "on_screen_text": "No rush", "visual_prompt": "Dark background with a warm accent line", "action": "triumph"},
            {"narration": "If this fictional sketch stayed with you, save the idea and share your own version in the comments.", "on_screen_text": "Your version", "visual_prompt": "Clean closing card inviting a gentle conversation", "action": "triumph"},
        ]
        title = _as_text(f"{topic}: a small turn", 70, "A small turn")
        description = f"An original {kind} about {topic}. The script was assembled locally with a transparent template; review it before publishing."
        tags = ["#originalstory", "#shorts", "#localcreator"]
        disclosure = "Original fictional story. The script was assembled locally from a template; review it before publishing."
        titles = [title, "One small detail changes the story", "A quiet next step"]
        expansions = [
            "Every second in the wilderness counts. Keeping a calm mind makes all the difference.",
            "A small careful step forward changes the course of the journey.",
            "The lesson stayed clear: resilience and patience overcome every obstacle.",
        ]

    scene_count = 6 if duration <= 45 else 8 if duration <= 60 else 10
    while len(scenes) < scene_count:
        last = scenes[-1]
        scenes.append({
            "narration": last["narration"],
            "on_screen_text": last["on_screen_text"],
            "visual_prompt": last["visual_prompt"],
            "action": last.get("action", "triumph"),
        })
    scenes = scenes[:scene_count]
    filler_index = 0
    while sum(len(scene["narration"].split()) for scene in scenes) < target_words and filler_index < len(expansions) * 4:
        s = scenes[filler_index % len(scenes)]
        s["narration"] = s["narration"].rstrip(".") + ". " + expansions[filler_index % len(expansions)]
        filler_index += 1
    log("Локальный сценарный конструктор собрал оригинальный черновик без LLM и без передачи темы в сеть.")
    captions = {platform: description for platform in ("youtube_shorts", "tiktok", "instagram_reels")}
    return {
        "title": title, "titles": titles, "hook": scenes[0]["narration"][:110],
        "description": description, "platform_captions": captions, "hashtags": tags,
        "disclosure": disclosure, "scenes": scenes,
        "script_engine": "Локальный сценарный шаблон (без LLM)",
    }


def generate_script(job: dict[str, Any], settings: Settings, log: Log) -> dict[str, Any]:
    target = settings.active_llm
    if not target:
        return _local_template_script(job, log)
    if target.is_cloud and not job.get("cloud_processing_allowed"):
        raise PipelineError(
            "Для облачного сценария нужно отдельное разрешение: тема и инструкция будут отправлены "
            "в настроенный внешний OpenAI-совместимый сервис."
        )
    location = "Облачная" if target.is_cloud else "Локальная"
    log(f"{location} LLM пишет оригинальный сценарий и пакет публикации…")
    try:
        raw = chat_completion(
            target,
            [
                {"role": "system", "content": "Отвечай только корректным JSON без markdown."},
                {"role": "user", "content": _story_prompt(job)},
            ],
            temperature=0.75,
            timeout=240,
        )
        data = _extract_json(raw)
        if not isinstance(data, dict):
            raise PipelineError("Локальная LLM вернула сценарий не в JSON-формате.")
        raw_scenes = data.get("scenes")
        if not isinstance(raw_scenes, list) or not 4 <= len(raw_scenes) <= 12:
            raise PipelineError("Сценарий должен содержать от 4 до 12 сцен.")
        scenes: list[dict[str, str]] = []
        for item in raw_scenes:
            if not isinstance(item, dict):
                continue
            narration = _as_text(item.get("narration"), 600)
            if len(narration.split()) < 4:
                continue
            scenes.append({
                "narration": narration,
                "on_screen_text": _as_text(item.get("on_screen_text"), 90, "Продолжение истории"),
                "visual_prompt": _as_text(item.get("visual_prompt"), 240, "Абстрактная сюжетная карточка"),
                "action": _as_text(item.get("action"), 30, ""),
            })
        if len(scenes) < 4:
            raise PipelineError("В сгенерированном сценарии слишком мало текста.")

        # Ensure narration words match duration target
        duration = int(job.get("duration_seconds", 60))
        target_words = int(duration * (2.2 if job.get("language") == "ru" else 2.4))
        expansions = [
            "Ледяной ветер пронизывал до костей, а мороз сковывал каждое движение.",
            "Снег предательски скрипел под сапогами, напоминая, что до темноты времени почти не осталось.",
            "Каждый удар топора отдавался эхом по спящей тайге, приближая спасение.",
            "Сухие еловые ветви плотно перекрыли доступ свирепому ветру, сохраняя драгоценное тепло.",
            "Спасительные языки пламени жадно поглощали бересту, отбрасывая пляшущие тени на вековые сосны.",
            "В непроглядной темноте за деревьями послышался глухой предупреждающий рык.",
            "Сердце колотилось в бешеном ритме, когда огонь факела встал непреодолимой стеной между мной и стаей.",
            "С первыми золотыми лучами солнца ледяной морок наконец рассеялся, подарив второй шанс на жизнь.",
            "Густой белый дым сигнального костра поднимался ровной стрелой прямо в ясное утреннее небо.",
            "Этот урок дикой природы доказал: человек способен выстоять в любых испытаниях."
        ]
        exp_idx = 0
        while sum(len(s["narration"].split()) for s in scenes) < int(target_words * 0.95) and exp_idx < len(expansions) * 4:
            s = scenes[exp_idx % len(scenes)]
            s["narration"] = s["narration"].rstrip(".") + ". " + expansions[exp_idx % len(expansions)]
            exp_idx += 1
    except Exception as error:
        log(f"{location} LLM недоступна или вернула ошибку ({error}). Переключаюсь на проверенный локальный сценарный шаблон…")
        return _local_template_script(job, log)
    tags = data.get("hashtags", [])
    if not isinstance(tags, list):
        tags = []
    clean_tags = []
    for tag in tags:
        value = _as_text(tag, 40)
        if value:
            clean_tags.append(value if value.startswith("#") else "#" + value.replace(" ", ""))
    title = _as_text(data.get("title"), 70, "Новая история")
    raw_titles = data.get("titles") if isinstance(data.get("titles"), list) else []
    title_variants: list[str] = []
    for item in [title, *raw_titles]:
        variant = _as_text(item, 70)
        if variant and variant not in title_variants:
            title_variants.append(variant)
    # A useful content kit should still have alternatives when a smaller LLM omits the new field.
    for fallback in (f"{title}: короткая история", f"Что произошло после этого? — {title}"):
        if len(title_variants) >= 3:
            break
        if fallback not in title_variants:
            title_variants.append(fallback[:70])
    raw_captions = data.get("platform_captions") if isinstance(data.get("platform_captions"), dict) else {}
    description = _as_text(data.get("description"), 280, "Создано с помощью ИИ.")
    captions = {
        platform: _as_text(raw_captions.get(platform), 220, description)
        for platform in ("youtube_shorts", "tiktok", "instagram_reels")
    }
    return {
        "title": title,
        "titles": title_variants[:3],
        "hook": _as_text(data.get("hook"), 110, scenes[0]["narration"][:110]),
        "description": description,
        "platform_captions": captions,
        "hashtags": clean_tags[:8],
        "disclosure": _as_text(data.get("disclosure"), 160, "Создано с помощью ИИ; история вымышленная."),
        "scenes": scenes,
        "script_engine": f"{location} LLM",
    }


# --- card artwork -----------------------------------------------------------


def _hex(value: str) -> tuple[int, int, int]:
    raw = value.lstrip("#")
    return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)


def _lerp_color(start: tuple[int, int, int], end: tuple[int, int, int], ratio: float) -> tuple[int, int, int]:
    return tuple(int(round(a + (b - a) * ratio)) for a, b in zip(start, end))


def _vertical_gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    width, height = size
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        draw.line([(0, y), (width, y)], fill=_lerp_color(top, bottom, y / max(1, height - 1)))
    return image


def _glow_blobs(image: Image.Image, accent: str, pale: str) -> Image.Image:
    """Soft out-of-focus light spots make flat cards look lit, not clip-art flat."""
    width, height = image.size
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.ellipse((-width * .45, -height * .16, width * .55, height * .38), fill=(*_hex(accent), 165))
    draw.ellipse((width * .55, height * .62, width * 1.45, height * 1.12), fill=(*_hex(accent), 70))
    draw.ellipse((width * .62, -height * .08, width * 1.15, height * .16), fill=(*_hex(pale), 46))
    layer = layer.filter(ImageFilter.GaussianBlur(radius=max(12, height // 11)))
    return Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")


def _legibility_shade(image: Image.Image) -> Image.Image:
    """Darken the caption strip and the top edge so white text stays readable."""
    width, height = image.size
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    bottom_start = round(height * .60)
    for y in range(bottom_start, height):
        alpha = round(150 * (y - bottom_start) / max(1, height - bottom_start))
        draw.line([(0, y), (width, y)], fill=(0, 0, 0, alpha))
    top_end = round(height * .14)
    for y in range(top_end):
        alpha = round(95 * (1 - y / max(1, top_end)))
        draw.line([(0, y), (width, y)], fill=(0, 0, 0, alpha))
    return Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/Library/Fonts/Arial Bold.ttf"]
        if bold else ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/Library/Fonts/Arial.ttf"]
    )
    for candidate in candidates:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default()


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, maximum: int) -> str:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        proposal = (current + " " + word).strip()
        if current and draw.textbbox((0, 0), proposal, font=font)[2] > maximum:
            lines.append(current)
            current = word
        else:
            current = proposal
    if current:
        lines.append(current)
    return "\n".join(lines[:5])


def _draw_centered(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    font: ImageFont.ImageFont,
    fill: str,
    spacing: int = 8,
    stroke: int = 0,
    stroke_fill: str = "#000000",
) -> None:
    left, top, right, bottom = box
    wrapped = _wrap(draw, text, font, right - left)
    bounds = draw.multiline_textbbox((0, 0), wrapped, font=font, spacing=spacing, align="center")
    x = left + ((right - left) - (bounds[2] - bounds[0])) / 2
    y = top + max(0, ((bottom - top) - (bounds[3] - bounds[1])) / 2)
    draw.multiline_text(
        (x, y), wrapped, font=font, fill=fill, spacing=spacing, align="center",
        stroke_width=stroke, stroke_fill=stroke_fill,
    )


def _progress_dots(draw: ImageDraw.ImageDraw, size: tuple[int, int], index: int, total: int, accent: str, pale: str) -> None:
    width, height = size
    radius = max(3, round(height * .0042))
    gap = radius * 4
    row_width = (total - 1) * gap
    y = round(height * .945)
    start_x = (width - row_width) / 2
    for dot in range(total):
        x = start_x + dot * gap
        box = (x - radius, y - radius, x + radius, y + radius)
        if dot == index:
            draw.ellipse(box, fill=accent)
        else:
            draw.ellipse(box, outline=pale, width=max(2, radius // 3))


def _draw_speech_bubble(
    draw: ImageDraw.ImageDraw,
    bbox: tuple[float, float, float, float],
    text: str,
    font: ImageFont.ImageFont,
    pointer_pos: tuple[float, float],
    bg: str = "#ffffff",
    border: str = "#38bdf8",
    text_color: str = "#090d16",
) -> None:
    x1, y1, x2, y2 = bbox
    r = max(10, int((y2 - y1) * 0.10))
    # Drop shadow for cartoon depth
    draw.rounded_rectangle((x1 + 3, y1 + 5, x2 + 3, y2 + 5), radius=r, fill="#050811")
    draw.rounded_rectangle((x1, y1, x2, y2), radius=r, fill=bg, outline=border, width=max(2, int(r * 0.16)))
    # Pointer triangle towards character
    px, py = pointer_pos
    bx = (x1 + x2) / 2
    pw = max(12, int(r * 0.35))
    triangle = [(bx - pw, y2), (bx + pw, y2), (px, py)]
    draw.polygon(triangle, fill=bg)
    draw.line([(bx - pw, y2), (px, py)], fill=border, width=max(2, int(r * 0.16)))
    draw.line([(px, py), (bx + pw, y2)], fill=border, width=max(2, int(r * 0.16)))
    # Centered legible text
    pad_x = int((x2 - x1) * 0.07)
    pad_y = int((y2 - y1) * 0.08)
    _draw_centered(
        draw, (x1 + pad_x, y1 + pad_y, x2 - pad_x, y2 - pad_y),
        text, font, text_color, spacing=max(4, int(pad_y * 0.2)),
        stroke=0, stroke_fill=bg,
    )


def _draw_vector_exclamation(draw: ImageDraw.ImageDraw, x: int, y: int, scale: float, color: str = "#ef4444") -> None:
    w = max(3, int(6 * scale))
    draw.line([(x, y), (x, y + int(24 * scale))], fill=color, width=w)
    draw.ellipse((x - w // 2, y + int(30 * scale), x + w // 2, y + int(30 * scale) + w), fill=color)


def _draw_vector_star(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int, color: str = "#fef08a") -> None:
    points = []
    for i in range(8):
        rad = i * math.pi / 4
        dist = r if i % 2 == 0 else r * 0.4
        points.append((cx + math.sin(rad) * dist, cy - math.cos(rad) * dist))
    draw.polygon(points, fill=color)


def _draw_beanie(draw: ImageDraw.ImageDraw, cx: int, cy: int, head_r: int, scale: float, color: str = "#ea580c") -> None:
    draw.polygon([
        (cx - head_r - int(4 * scale), cy - int(8 * scale)),
        (cx + head_r + int(4 * scale), cy - int(8 * scale)),
        (cx + int(24 * scale), cy - head_r - int(28 * scale)),
        (cx - int(24 * scale), cy - head_r - int(28 * scale)),
    ], fill=color)
    draw.rounded_rectangle([
        cx - head_r - int(6 * scale), cy - int(18 * scale),
        cx + head_r + int(6 * scale), cy - int(6 * scale),
    ], radius=int(6 * scale), fill="#c2410c")
    draw.ellipse((cx - int(12 * scale), cy - head_r - int(38 * scale), cx + int(12 * scale), cy - head_r - int(18 * scale)), fill="#fb923c")


def _draw_doodle_face(draw: ImageDraw.ImageDraw, cx: int, cy: int, head_r: int, scale: float, emotion: str = "determined", phase: float = 0.0) -> None:
    draw.ellipse((cx - head_r - int(3 * scale), cy - head_r - int(3 * scale), cx + head_r + int(3 * scale), cy + head_r + int(3 * scale)), fill="#090d16")
    draw.ellipse((cx - head_r, cy - head_r, cx + head_r, cy + head_r), fill="#ffffff")

    is_blink = phase > 0 and (int(phase * 10) % 28 in (0, 1))
    eye_y = cy - int(4 * scale)

    if is_blink:
        draw.line([(cx - int(20 * scale), eye_y), (cx - int(6 * scale), eye_y)], fill="#090d16", width=max(2, int(4 * scale)))
        draw.line([(cx + int(6 * scale), eye_y), (cx + int(20 * scale), eye_y)], fill="#090d16", width=max(2, int(4 * scale)))
    elif emotion == "scared":
        draw.ellipse((cx - int(22 * scale), eye_y - int(12 * scale), cx - int(4 * scale), eye_y + int(12 * scale)), fill="#ffffff", outline="#090d16", width=max(2, int(3 * scale)))
        draw.ellipse((cx + int(4 * scale), eye_y - int(12 * scale), cx + int(22 * scale), eye_y + int(12 * scale)), fill="#ffffff", outline="#090d16", width=max(2, int(3 * scale)))
        draw.ellipse((cx - int(15 * scale), eye_y - int(3 * scale), cx - int(11 * scale), eye_y + int(3 * scale)), fill="#090d16")
        draw.ellipse((cx + int(11 * scale), eye_y - int(3 * scale), cx + int(15 * scale), eye_y + int(3 * scale)), fill="#090d16")
        draw.ellipse((cx - int(14 * scale), cy + int(10 * scale), cx + int(14 * scale), cy + int(30 * scale)), fill="#e11d48", outline="#090d16", width=2)
        sweat_offset = int((phase * 40 * scale) % (35 * scale)) if phase > 0 else 0
        draw.ellipse((cx + int(28 * scale), cy - int(16 * scale) + sweat_offset, cx + int(38 * scale), cy - int(6 * scale) + sweat_offset), fill="#38bdf8")
    elif emotion == "victory":
        draw.arc((cx - int(22 * scale), eye_y - int(10 * scale), cx - int(6 * scale), eye_y + int(10 * scale)), 180, 360, fill="#090d16", width=max(2, int(4 * scale)))
        draw.arc((cx + int(6 * scale), eye_y - int(10 * scale), cx + int(22 * scale), eye_y + int(10 * scale)), 180, 360, fill="#090d16", width=max(2, int(4 * scale)))
        draw.ellipse((cx - int(30 * scale), cy + int(4 * scale), cx - int(18 * scale), cy + int(14 * scale)), fill="#f43f5e")
        draw.ellipse((cx + int(18 * scale), cy + int(4 * scale), cx + int(30 * scale), cy + int(14 * scale)), fill="#f43f5e")
        draw.arc((cx - int(18 * scale), cy + int(6 * scale), cx + int(18 * scale), cy + int(24 * scale)), 10, 170, fill="#090d16", width=max(2, int(4 * scale)))
    elif emotion == "relieved":
        draw.arc((cx - int(20 * scale), eye_y - int(8 * scale), cx - int(6 * scale), eye_y + int(8 * scale)), 180, 360, fill="#090d16", width=max(2, int(4 * scale)))
        draw.arc((cx + int(6 * scale), eye_y - int(8 * scale), cx + int(20 * scale), eye_y + int(8 * scale)), 180, 360, fill="#090d16", width=max(2, int(4 * scale)))
        draw.ellipse((cx - int(28 * scale), cy + int(4 * scale), cx - int(18 * scale), cy + int(14 * scale)), fill="#f43f5e")
        draw.ellipse((cx + int(18 * scale), cy + int(4 * scale), cx + int(28 * scale), cy + int(14 * scale)), fill="#f43f5e")
        draw.arc((cx - int(14 * scale), cy + int(8 * scale), cx + int(14 * scale), cy + int(20 * scale)), 10, 170, fill="#090d16", width=max(2, int(3 * scale)))
    else:
        draw.ellipse((cx - int(20 * scale), eye_y - int(10 * scale), cx - int(6 * scale), eye_y + int(12 * scale)), fill="#090d16")
        draw.ellipse((cx + int(6 * scale), eye_y - int(10 * scale), cx + int(20 * scale), eye_y + int(12 * scale)), fill="#090d16")
        draw.ellipse((cx - int(16 * scale), eye_y - int(7 * scale), cx - int(11 * scale), eye_y - int(2 * scale)), fill="#ffffff")
        draw.ellipse((cx + int(10 * scale), eye_y - int(7 * scale), cx + int(15 * scale), eye_y - int(2 * scale)), fill="#ffffff")
        draw.ellipse((cx - int(30 * scale), cy + int(4 * scale), cx - int(18 * scale), cy + int(14 * scale)), fill="#f43f5e")
        draw.ellipse((cx + int(18 * scale), cy + int(4 * scale), cx + int(30 * scale), cy + int(14 * scale)), fill="#f43f5e")
        mouth_talk = int(abs(math.sin(phase * 13.0)) * 9 * scale) if phase > 0 else 0
        if mouth_talk > 2:
            draw.ellipse((cx - int(10 * scale), cy + int(8 * scale), cx + int(10 * scale), cy + int(8 * scale) + mouth_talk), fill="#e11d48", outline="#090d16", width=2)
        else:
            draw.arc((cx - int(15 * scale), cy + int(8 * scale), cx + int(15 * scale), cy + int(22 * scale)), 10, 170, fill="#090d16", width=max(2, int(3 * scale)))


def _draw_jacket_torso(draw: ImageDraw.ImageDraw, cx: int, neck_y: int, hip_y: int, scale: float, color: str = "#ea580c") -> None:
    draw.polygon([
        (cx - int(30 * scale), neck_y + int(6 * scale)),
        (cx + int(30 * scale), neck_y + int(6 * scale)),
        (cx + int(36 * scale), hip_y),
        (cx - int(36 * scale), hip_y),
    ], fill=color, outline="#090d16", width=max(2, int(4 * scale)))
    draw.line([(cx, neck_y + int(6 * scale)), (cx, hip_y)], fill="#c2410c", width=max(2, int(3 * scale)))
    draw.line([(cx - int(14 * scale), neck_y + int(6 * scale)), (cx, neck_y + int(14 * scale)), (cx + int(14 * scale), neck_y + int(6 * scale))], fill="#ffffff", width=max(2, int(3 * scale)))


def _draw_character(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    scale: float,
    pose_idx: int,
    accent: str,
    pale: str,
    dark: str,
    phase: float = 0.0,
) -> None:
    """Draw an expressive cartoon doodle character with distinct poses, animated breathing, and talking."""
    head_r = int(45 * scale)
    bob_y = int(math.sin(phase * 4.5) * 6 * scale) if phase > 0 else 0
    head_y = cy - int(240 * scale) + bob_y

    # Ground shadow
    draw.ellipse((cx - int(80 * scale), cy - int(15 * scale), cx + int(80 * scale), cy + int(15 * scale)), fill="#050811")

    pose = pose_idx % 4
    emotion = "scared" if pose == 2 else "victory" if pose == 3 else "determined"

    shiver_x = int(math.sin(phase * 28.0) * 4 * scale) if (pose == 2 and phase > 0) else 0
    hcx = cx + shiver_x

    _draw_beanie(draw, hcx, head_y, head_r, scale)
    _draw_doodle_face(draw, hcx, head_y, head_r, scale, emotion, phase)

    neck_y = head_y + head_r
    hip_y = neck_y + int(90 * scale)
    _draw_jacket_torso(draw, hcx, neck_y, hip_y, scale)

    # Backpack
    draw.rounded_rectangle([hcx - int(44 * scale), neck_y + int(12 * scale), hcx - int(26 * scale), neck_y + int(75 * scale)], radius=int(6 * scale), fill="#78350f", outline="#090d16", width=max(2, int(3 * scale)))

    # Pose specific limbs & accessories
    knee_y = hip_y + int(45 * scale)
    foot_y = cy

    if pose == 2:  # Panic clutching head
        _draw_vector_exclamation(draw, hcx + int(50 * scale), head_y - int(45 * scale), scale)
        _draw_vector_exclamation(draw, hcx + int(65 * scale), head_y - int(45 * scale), scale)
        arm_j = int(math.sin(phase * 24.0) * 5 * scale) if phase > 0 else 0
        draw.line([(hcx - int(25 * scale), neck_y + int(15 * scale)), (hcx - int(48 * scale) + arm_j, neck_y), (hcx - int(40 * scale), head_y + int(10 * scale))], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(hcx + int(25 * scale), neck_y + int(15 * scale)), (hcx + int(48 * scale) - arm_j, neck_y), (hcx + int(40 * scale), head_y + int(10 * scale))], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(hcx - int(16 * scale), hip_y), (hcx - int(35 * scale) + arm_j, foot_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([hcx - int(50 * scale) + arm_j, foot_y - int(10 * scale), hcx - int(20 * scale) + arm_j, foot_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
        draw.line([(hcx + int(16 * scale), hip_y), (hcx + int(35 * scale) - arm_j, foot_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([hcx + int(20 * scale) - arm_j, foot_y - int(10 * scale), hcx + int(50 * scale) - arm_j, foot_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
    elif pose == 1:  # Thinking / Hand on chin
        draw.line([(hcx - int(25 * scale), neck_y + int(15 * scale)), (hcx - int(38 * scale), neck_y + int(50 * scale)), (hcx - int(15 * scale), hip_y)], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(hcx + int(25 * scale), neck_y + int(15 * scale)), (hcx + int(40 * scale), neck_y + int(35 * scale)), (hcx + int(18 * scale), head_y + int(25 * scale))], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(hcx - int(16 * scale), hip_y), (hcx - int(24 * scale), knee_y), (hcx - int(25 * scale), foot_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([hcx - int(40 * scale), foot_y - int(10 * scale), hcx - int(10 * scale), foot_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
        draw.line([(hcx + int(16 * scale), hip_y), (hcx + int(24 * scale), knee_y), (hcx + int(25 * scale), foot_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([hcx + int(10 * scale), foot_y - int(10 * scale), hcx + int(40 * scale), foot_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
    elif pose == 3:  # Double celebration V-arms \o/
        arm_wave = int(math.sin(phase * 8.0) * 14 * scale) if phase > 0 else 0
        draw.line([(hcx - int(24 * scale), neck_y + int(16 * scale)), (hcx - int(55 * scale), neck_y - int(25 * scale)), (hcx - int(68 * scale), neck_y - int(65 * scale) + arm_wave)], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(hcx + int(24 * scale), neck_y + int(16 * scale)), (hcx + int(55 * scale), neck_y - int(25 * scale)), (hcx + int(68 * scale), neck_y - int(65 * scale) - arm_wave)], fill="#090d16", width=max(2, int(6 * scale)))
        _draw_vector_star(draw, hcx + int(55 * scale), head_y - int(55 * scale), int(18 * scale))
        _draw_vector_star(draw, hcx - int(75 * scale), head_y - int(55 * scale), int(16 * scale))
        draw.line([(hcx - int(16 * scale), hip_y), (hcx - int(30 * scale), foot_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([hcx - int(45 * scale), foot_y - int(10 * scale), hcx - int(15 * scale), foot_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
        draw.line([(hcx + int(16 * scale), hip_y), (hcx + int(30 * scale), foot_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([hcx + int(15 * scale), foot_y - int(10 * scale), hcx + int(45 * scale), foot_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
    else:  # Waving hand
        wave_dx = int(math.sin(phase * 8.0) * 18 * scale) if phase > 0 else 0
        draw.line([(hcx - int(24 * scale), neck_y + int(16 * scale)), (hcx - int(52 * scale), neck_y - int(20 * scale)), (hcx - int(70 * scale) + wave_dx, neck_y - int(60 * scale))], fill="#090d16", width=max(2, int(6 * scale)))
        draw.ellipse((hcx - int(80 * scale) + wave_dx, neck_y - int(70 * scale), hcx - int(60 * scale) + wave_dx, neck_y - int(50 * scale)), fill="#ffffff", outline="#090d16", width=2)
        draw.line([(hcx + int(24 * scale), neck_y + int(16 * scale)), (hcx + int(42 * scale), neck_y + int(35 * scale)), (hcx + int(65 * scale), neck_y + int(30 * scale))], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(hcx - int(16 * scale), hip_y), (hcx - int(25 * scale), foot_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([hcx - int(40 * scale), foot_y - int(10 * scale), hcx - int(10 * scale), foot_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
        draw.line([(hcx + int(16 * scale), hip_y), (hcx + int(25 * scale), foot_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([hcx + int(10 * scale), foot_y - int(10 * scale), hcx + int(40 * scale), foot_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)


def draw_action_scene(
    draw: ImageDraw.ImageDraw,
    action: str,
    cx: int,
    cy: int,
    scale: float,
    width: int,
    height: int,
    accent: str = "#38bdf8",
    pale: str = "#94a3b8",
    dark: str = "#0f172a",
    phase: float = 0.0,
) -> None:
    """Render full narrative environment, survival props, and animated character performing the action."""
    ground_y = cy
    head_r = int(45 * scale)

    # 1. EXPLORE: Walking through deep forest wilderness with cycle
    if action == "explore":
        for tx in range(50, width, 130):
            sway = int(math.sin(phase * 2.0 + tx * 0.04) * 6 * scale) if phase > 0 else 0
            draw.polygon([(tx, ground_y), (tx + 30 + sway, ground_y - int(180 * scale)), (tx + 60, ground_y)], fill="#1e293b")
            draw.polygon([(tx + 10, ground_y - int(90 * scale)), (tx + 30 + sway, ground_y - int(250 * scale)), (tx + 50, ground_y - int(90 * scale))], fill="#0f172a")
        draw.line([(0, ground_y), (width, ground_y)], fill="#475569", width=max(2, int(4 * scale)))

        walk_cycle = phase * 6.5
        leg_swing = math.sin(walk_cycle) * 26 * scale if phase > 0 else 0
        body_bob = abs(math.sin(walk_cycle)) * 6 * scale if phase > 0 else 0
        char_cx = cx
        head_y = ground_y - int(240 * scale) - int(body_bob)
        _draw_beanie(draw, char_cx, head_y, head_r, scale)
        _draw_doodle_face(draw, char_cx, head_y, head_r, scale, "determined", phase)
        neck_y = head_y + head_r
        hip_y = neck_y + int(90 * scale)
        _draw_jacket_torso(draw, char_cx, neck_y, hip_y, scale)

        draw.rounded_rectangle([char_cx - int(44 * scale), neck_y + int(12 * scale), char_cx - int(26 * scale), neck_y + int(75 * scale)], radius=int(6 * scale), fill="#78350f", outline="#090d16", width=max(2, int(3 * scale)))

        knee_y = hip_y + int(45 * scale)
        left_foot_x = char_cx - int(25 * scale) - int(leg_swing)
        draw.line([(char_cx - int(16 * scale), hip_y), (char_cx - int(20 * scale) - int(leg_swing * 0.5), knee_y), (left_foot_x, ground_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([left_foot_x - int(15 * scale), ground_y - int(10 * scale), left_foot_x + int(15 * scale), ground_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
        right_foot_x = char_cx + int(25 * scale) + int(leg_swing)
        draw.line([(char_cx + int(16 * scale), hip_y), (char_cx + int(20 * scale) + int(leg_swing * 0.5), knee_y), (right_foot_x, ground_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([right_foot_x - int(15 * scale), ground_y - int(10 * scale), right_foot_x + int(15 * scale), ground_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)

        if phase > 0:
            puff_x = char_cx - int(40 * scale)
            draw.ellipse((puff_x - int(10 * scale), ground_y - int(12 * scale), puff_x + int(10 * scale), ground_y - int(2 * scale)), fill="#94a3b8")

        staff_dx = int(math.sin(walk_cycle) * 15 * scale) if phase > 0 else 0
        draw.line([(char_cx - int(26 * scale), neck_y + int(16 * scale)), (char_cx - int(35 * scale), neck_y + int(45 * scale)), (char_cx - int(10 * scale), neck_y + int(65 * scale))], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(char_cx + int(26 * scale), neck_y + int(16 * scale)), (char_cx + int(42 * scale), neck_y + int(40 * scale)), (char_cx + int(52 * scale) + staff_dx, neck_y + int(60 * scale))], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(char_cx + int(52 * scale) + staff_dx, head_y + int(20 * scale)), (char_cx + int(55 * scale) + staff_dx, ground_y)], fill="#78350f", width=max(2, int(6 * scale)))

    # 2. CRAFT: Chopping tree with stone axe and building shelter
    elif action == "craft":
        tx = int(width * 0.22)
        draw.rectangle((tx - int(38 * scale), ground_y - int(340 * scale), tx + int(38 * scale), ground_y), fill="#78350f", outline="#090d16", width=3)
        draw.polygon([(tx, ground_y - int(440 * scale)), (tx - int(130 * scale), ground_y - int(280 * scale)), (tx + int(130 * scale), ground_y - int(280 * scale))], fill="#15803d", outline="#090d16", width=3)
        notch_y = ground_y - int(140 * scale)
        draw.polygon([(tx + int(38 * scale), notch_y - int(25 * scale)), (tx + int(15 * scale), notch_y), (tx + int(38 * scale), notch_y + int(25 * scale))], fill="#fef08a")

        sx = int(width * 0.8)
        draw.polygon([(sx - int(120 * scale), ground_y), (sx + int(50 * scale), ground_y), (sx - int(35 * scale), ground_y - int(200 * scale))], fill="#92400e", outline="#090d16", width=3)
        draw.polygon([(sx - int(90 * scale), ground_y), (sx + int(20 * scale), ground_y), (sx - int(35 * scale), ground_y - int(160 * scale))], fill="#15803d")

        draw.line([(0, ground_y), (width, ground_y)], fill="#475569", width=max(2, int(4 * scale)))

        char_cx = int(width * 0.5)
        head_y = ground_y - int(240 * scale)
        _draw_beanie(draw, char_cx, head_y, head_r, scale)
        _draw_doodle_face(draw, char_cx, head_y, head_r, scale, "determined", phase)
        neck_y = head_y + head_r
        hip_y = neck_y + int(90 * scale)
        _draw_jacket_torso(draw, char_cx, neck_y, hip_y, scale)

        draw.line([(char_cx - int(18 * scale), hip_y), (char_cx - int(30 * scale), ground_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([char_cx - int(45 * scale), ground_y - int(10 * scale), char_cx - int(15 * scale), ground_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
        draw.line([(char_cx + int(18 * scale), hip_y), (char_cx + int(35 * scale), ground_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([char_cx + int(20 * scale), ground_y - int(10 * scale), char_cx + int(50 * scale), ground_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)

        chop_cycle = (phase * 1.8) % 1.0 if phase > 0 else 0.8
        if chop_cycle < 0.55:
            p = chop_cycle / 0.55
            hand_x = char_cx + int(10 * scale - p * 30 * scale)
            hand_y = head_y - int(p * 50 * scale)
            axe_top_x = hand_x - int(35 * scale)
            axe_top_y = hand_y - int(45 * scale)
            draw.line([(char_cx, neck_y + int(15 * scale)), (hand_x, hand_y)], fill="#090d16", width=max(2, int(6 * scale)))
            draw.line([(hand_x, hand_y), (axe_top_x, axe_top_y)], fill="#78350f", width=max(2, int(7 * scale)))
            draw.polygon([(axe_top_x - int(15 * scale), axe_top_y - int(12 * scale)), (axe_top_x + int(15 * scale), axe_top_y - int(18 * scale)), (axe_top_x, axe_top_y + int(18 * scale))], fill="#94a3b8", outline="#090d16", width=2)
        elif chop_cycle < 0.75:
            p = (chop_cycle - 0.55) / 0.20
            hand_x = char_cx - int(20 * scale + p * 40 * scale)
            hand_y = head_y + int(30 * scale + p * 50 * scale)
            axe_top_x = hand_x - int(40 * scale)
            axe_top_y = hand_y - int(10 * scale)
            draw.arc((tx, ground_y - int(260 * scale), char_cx + int(20 * scale), ground_y - int(60 * scale)), 120, 240, fill="#38bdf8", width=max(3, int(6 * scale)))
            draw.line([(char_cx, neck_y + int(15 * scale)), (hand_x, hand_y)], fill="#090d16", width=max(2, int(6 * scale)))
            draw.line([(hand_x, hand_y), (axe_top_x, axe_top_y)], fill="#78350f", width=max(2, int(7 * scale)))
            draw.polygon([(axe_top_x - int(15 * scale), axe_top_y - int(15 * scale)), (axe_top_x, axe_top_y - int(25 * scale)), (axe_top_x + int(10 * scale), axe_top_y + int(15 * scale))], fill="#94a3b8", outline="#090d16", width=2)
        else:
            p = (chop_cycle - 0.75) / 0.25
            axe_head_x = tx + int(38 * scale)
            axe_head_y = notch_y
            hand_x = char_cx - int(45 * scale)
            draw.line([(char_cx, neck_y + int(15 * scale)), (hand_x, notch_y - int(10 * scale))], fill="#090d16", width=max(2, int(6 * scale)))
            draw.line([(hand_x, notch_y - int(10 * scale)), (axe_head_x, axe_head_y)], fill="#78350f", width=max(2, int(7 * scale)))
            draw.polygon([(axe_head_x - int(10 * scale), axe_head_y - int(20 * scale)), (axe_head_x + int(15 * scale), axe_head_y), (axe_head_x - int(10 * scale), axe_head_y + int(20 * scale))], fill="#94a3b8", outline="#090d16", width=2)
            _draw_vector_star(draw, axe_head_x + int(12 * scale), axe_head_y - int(25 * scale), int(16 * scale), "#f59e0b")
            for i, (dx, dy) in enumerate([(35, -45), (55, -20), (40, 25)]):
                cx_chip = tx + int((38 + dx * p) * scale)
                cy_chip = notch_y + int((dy * p + 35 * p * p) * scale)
                draw.polygon([(cx_chip, cy_chip), (cx_chip + int(12 * scale), cy_chip - int(6 * scale)), (cx_chip + int(6 * scale), cy_chip + int(8 * scale))], fill="#fbbf24")

    # 3. CAMPFIRE: Midnight survival campfire with dancing flames & rising sparks
    elif action == "campfire":
        draw.ellipse((width - int(140 * scale), int(120 * scale), width - int(80 * scale), int(180 * scale)), fill="#fef08a")
        draw.ellipse((width - int(155 * scale), int(115 * scale), width - int(95 * scale), int(175 * scale)), fill="#050811")
        for sx, sy in [(100, 140), (220, 100), (350, 160), (480, 110), (620, 170), (740, 130)]:
            draw.ellipse((sx - int(3 * scale), sy - int(3 * scale), sx + int(3 * scale), sy + int(3 * scale)), fill="#f8fafc")

        draw.line([(0, ground_y), (width, ground_y)], fill="#334155", width=max(2, int(4 * scale)))
        fx = width // 2
        fy = ground_y

        draw.ellipse((fx - int(120 * scale), fy - int(30 * scale), fx + int(120 * scale), fy + int(30 * scale)), fill="#451a03")
        draw.line([(fx - int(50 * scale), fy)], fill="#78350f", width=max(3, int(12 * scale)))
        draw.line([(fx - int(35 * scale), fy), (fx + int(35 * scale), fy - int(24 * scale))], fill="#92400e", width=max(2, int(10 * scale)))

        flame_h = int(math.sin(phase * 11.0) * 18 * scale) if phase > 0 else 0
        flame_w = int(math.cos(phase * 8.0) * 10 * scale) if phase > 0 else 0
        draw.polygon([(fx - int(42 * scale), fy), (fx + flame_w, fy - int(115 * scale) + flame_h), (fx + int(42 * scale), fy)], fill="#ea580c")
        draw.polygon([(fx - int(26 * scale), fy), (fx - flame_w // 2, fy - int(85 * scale) + flame_h // 2), (fx + int(26 * scale), fy)], fill="#facc15")
        draw.polygon([(fx - int(14 * scale), fy), (fx, fy - int(55 * scale) + flame_h // 3), (fx + int(14 * scale), fy)], fill="#ffffff")

        for i in range(6):
            ember_p = (phase * 1.3 + i * 0.20) % 1.0 if phase > 0 else (i * 0.2)
            ey = int(fy - int(35 * scale) - ember_p * 200 * scale)
            ex = int(fx + math.sin(phase * 4.0 + i * 2.0) * (20 + i * 5) * scale)
            er = max(2, int((1.0 - ember_p * 0.4) * 4 * scale))
            draw.ellipse((ex - er, ey - er, ex + er, ey + er), fill="#fef08a")

        char_cx = fx - int(140 * scale)
        head_y = ground_y - int(190 * scale)
        _draw_beanie(draw, char_cx, head_y, head_r, scale)
        _draw_doodle_face(draw, char_cx, head_y, head_r, scale, "determined", phase)
        neck_y = head_y + head_r
        hip_y = neck_y + int(75 * scale)
        _draw_jacket_torso(draw, char_cx, neck_y, hip_y, scale)

        draw.rounded_rectangle([char_cx - int(45 * scale), ground_y - int(45 * scale), char_cx + int(35 * scale), ground_y], radius=int(6 * scale), fill="#78350f", outline="#090d16", width=2)
        draw.line([(char_cx + int(10 * scale), hip_y), (char_cx + int(50 * scale), ground_y - int(10 * scale))], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([char_cx + int(45 * scale), ground_y - int(15 * scale), char_cx + int(70 * scale), ground_y - int(5 * scale)], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)

        arm_sway = int(math.sin(phase * 3.0) * 8 * scale) if phase > 0 else 0
        palm_x = fx - int(45 * scale) + arm_sway
        palm_y = fy - int(45 * scale)
        draw.line([(char_cx + int(20 * scale), neck_y + int(20 * scale)), (palm_x, palm_y)], fill="#090d16", width=max(2, int(6 * scale)))
        draw.ellipse((palm_x - int(8 * scale), palm_y - int(8 * scale), palm_x + int(8 * scale), palm_y + int(8 * scale)), fill="#facc15")

    # 4. DANGER: Predators in the dark & defending with blazing torch
    elif action == "danger":
        draw.ellipse((width - int(240 * scale), ground_y - int(160 * scale), width, ground_y + int(20 * scale)), fill="#090d16")
        pred_blink = phase > 0 and (int(phase * 7) % 24 in (0, 1))
        if not pred_blink:
            for ex1, ey1 in [(width - int(160 * scale), ground_y - int(105 * scale)), (width - int(95 * scale), ground_y - int(120 * scale)), (width - int(60 * scale), ground_y - int(80 * scale))]:
                draw.ellipse((ex1, ey1, ex1 + int(15 * scale), ey1 + int(12 * scale)), fill="#facc15")
                draw.ellipse((ex1 + int(22 * scale), ey1, ex1 + int(37 * scale), ey1 + int(12 * scale)), fill="#facc15")
                draw.ellipse((ex1 + int(6 * scale), ey1 + int(2 * scale), ex1 + int(10 * scale), ey1 + int(10 * scale)), fill="#000000")
                draw.ellipse((ex1 + int(28 * scale), ey1 + int(2 * scale), ex1 + int(32 * scale), ey1 + int(10 * scale)), fill="#000000")

        draw.line([(0, ground_y), (width, ground_y)], fill="#334155", width=max(2, int(4 * scale)))

        shiver = int(math.sin(phase * 26.0) * 5 * scale) if phase > 0 else 0
        char_cx = int(width * 0.38) + shiver
        head_y = ground_y - int(240 * scale)
        _draw_beanie(draw, char_cx, head_y, head_r, scale)
        _draw_doodle_face(draw, char_cx, head_y, head_r, scale, "scared", phase)
        neck_y = head_y + head_r
        hip_y = neck_y + int(90 * scale)
        _draw_jacket_torso(draw, char_cx, neck_y, hip_y, scale)

        _draw_vector_exclamation(draw, char_cx + int(50 * scale), head_y - int(45 * scale), scale)
        _draw_vector_exclamation(draw, char_cx + int(65 * scale), head_y - int(45 * scale), scale)

        draw.line([(char_cx - int(16 * scale), hip_y), (char_cx - int(35 * scale), ground_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([char_cx - int(50 * scale), ground_y - int(10 * scale), char_cx - int(20 * scale), ground_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
        draw.line([(char_cx + int(16 * scale), hip_y), (char_cx + int(35 * scale), ground_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([char_cx + int(20 * scale), ground_y - int(10 * scale), char_cx + int(50 * scale), ground_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)

        torch_x = char_cx + int(85 * scale)
        torch_y = head_y + int(15 * scale)
        draw.line([(char_cx + int(20 * scale), neck_y + int(20 * scale)), (torch_x, torch_y)], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(torch_x, torch_y + int(35 * scale)), (torch_x, torch_y - int(15 * scale))], fill="#78350f", width=max(2, int(8 * scale)))

        tf_w = int(math.cos(phase * 14.0) * 8 * scale) if phase > 0 else 0
        tf_h = int(math.sin(phase * 16.0) * 14 * scale) if phase > 0 else 0
        draw.polygon([(torch_x - int(15 * scale), torch_y - int(15 * scale)), (torch_x + int(35 * scale) + tf_w, torch_y - int(60 * scale) + tf_h), (torch_x + int(15 * scale), torch_y - int(15 * scale))], fill="#ea580c")
        draw.polygon([(torch_x - int(8 * scale), torch_y - int(15 * scale)), (torch_x + int(20 * scale) + tf_w // 2, torch_y - int(45 * scale) + tf_h // 2), (torch_x + int(8 * scale), torch_y - int(15 * scale))], fill="#facc15")

    # 5. SURVIVE: Dawn morning horizon, smoldering coals, relief
    elif action == "survive":
        draw.ellipse((width // 2 - int(240 * scale), ground_y - int(140 * scale), width // 2 + int(240 * scale), ground_y + int(140 * scale)), fill="#ea580c")
        draw.ellipse((width // 2 - int(170 * scale), ground_y - int(95 * scale), width // 2 + int(170 * scale), ground_y + int(95 * scale)), fill="#f59e0b")
        draw.ellipse((width // 2 - int(100 * scale), ground_y - int(50 * scale), width // 2 + int(100 * scale), ground_y + int(50 * scale)), fill="#fef08a")

        draw.ellipse((int(width * 0.22) - int(40 * scale), ground_y - int(15 * scale), int(width * 0.22) + int(40 * scale), ground_y + int(10 * scale)), fill="#991b1b")
        for i in range(3):
            sp = (phase * 0.4 + i * 0.3) % 1.0 if phase > 0 else (i * 0.3)
            sy = int(ground_y - int(20 * scale) - sp * 140 * scale)
            sx = int(width * 0.22 + math.sin(phase * 3.0 + i) * 15 * scale)
            draw.ellipse((sx - int(8 * scale), sy - int(8 * scale), sx + int(8 * scale), sy + int(8 * scale)), fill="#64748b")

        draw.line([(0, ground_y), (width, ground_y)], fill="#475569", width=max(2, int(4 * scale)))

        char_cx = int(width * 0.6)
        breathe = int(math.sin(phase * 3.0) * 6 * scale) if phase > 0 else 0
        head_y = ground_y - int(210 * scale) - breathe
        _draw_beanie(draw, char_cx, head_y, head_r, scale)
        _draw_doodle_face(draw, char_cx, head_y, head_r, scale, "relieved", phase)
        neck_y = head_y + head_r
        hip_y = neck_y + int(80 * scale)
        _draw_jacket_torso(draw, char_cx, neck_y, hip_y, scale)

        draw.line([(char_cx - int(16 * scale), hip_y), (char_cx - int(40 * scale), ground_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([char_cx - int(55 * scale), ground_y - int(10 * scale), char_cx - int(25 * scale), ground_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
        draw.line([(char_cx + int(16 * scale), hip_y), (char_cx + int(35 * scale), ground_y)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([char_cx + int(20 * scale), ground_y - int(10 * scale), char_cx + int(50 * scale), ground_y], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)

        wipe_x = int(math.sin(phase * 2.5) * 10 * scale) if phase > 0 else 0
        draw.line([(char_cx + int(20 * scale), neck_y + int(20 * scale)), (char_cx + int(25 * scale) + wipe_x, head_y - int(5 * scale))], fill="#090d16", width=max(2, int(6 * scale)))
        draw.ellipse((char_cx - int(35 * scale), head_y + int(5 * scale), char_cx - int(20 * scale), head_y + int(20 * scale)), fill="#cbd5e1")

    # 6. TRIUMPH: Golden sunrise, beacon smoke signal, arms up in victory!
    else:
        sun_y = ground_y - int(110 * scale)
        draw.ellipse((width // 2 - int(110 * scale), sun_y - int(110 * scale), width // 2 + int(110 * scale), sun_y + int(110 * scale)), fill="#f59e0b")

        for i in range(5):
            puff_p = (phase * 0.7 + i * 0.22) % 1.0 if phase > 0 else (i * 0.2)
            py = int(ground_y - int(80 * scale) - puff_p * 340 * scale)
            px = int(width * 0.78 + math.sin(phase * 2.5 + i * 1.5) * 22 * scale)
            pr = int((18 + puff_p * 32) * scale)
            draw.ellipse((px - pr, py - pr, px + pr, py + pr), fill="#94a3b8")

        hx = int(width * 0.35)
        hy = int(height * 0.18)
        draw.line([(hx - int(40 * scale), hy - int(10 * scale)), (hx + int(40 * scale), hy - int(10 * scale))], fill="#0f172a", width=max(2, int(4 * scale)))
        draw.ellipse((hx - int(25 * scale), hy - int(8 * scale), hx + int(25 * scale), hy + int(14 * scale)), fill="#0f172a")
        draw.line([(hx + int(20 * scale), hy), (hx + int(50 * scale), hy - int(8 * scale))], fill="#0f172a", width=max(2, int(3 * scale)))

        draw.line([(0, ground_y), (width, ground_y)], fill="#475569", width=max(2, int(4 * scale)))

        jump = -abs(int(math.sin(phase * 5.5) * 28 * scale)) if phase > 0 else -int(15 * scale)
        char_cx = int(width * 0.32)
        head_y = ground_y - int(250 * scale) + jump
        _draw_beanie(draw, char_cx, head_y, head_r, scale)
        _draw_doodle_face(draw, char_cx, head_y, head_r, scale, "victory", phase)
        neck_y = head_y + head_r
        hip_y = neck_y + int(85 * scale)
        _draw_jacket_torso(draw, char_cx, neck_y, hip_y, scale)

        draw.line([(char_cx - int(16 * scale), hip_y), (char_cx - int(32 * scale), ground_y - int(30 * scale) + jump)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([char_cx - int(45 * scale), ground_y - int(40 * scale) + jump, char_cx - int(15 * scale), ground_y - int(30 * scale) + jump], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)
        draw.line([(char_cx + int(16 * scale), hip_y), (char_cx + int(32 * scale), ground_y - int(30 * scale) + jump)], fill="#090d16", width=max(3, int(7 * scale)))
        draw.rounded_rectangle([char_cx + int(15 * scale), ground_y - int(40 * scale) + jump, char_cx + int(45 * scale), ground_y - int(30 * scale) + jump], radius=int(3 * scale), fill="#92400e", outline="#090d16", width=2)

        arm_wave = int(math.sin(phase * 7.0) * 14 * scale) if phase > 0 else 0
        draw.line([(char_cx - int(24 * scale), neck_y + int(16 * scale)), (char_cx - int(55 * scale), neck_y - int(25 * scale)), (char_cx - int(68 * scale), neck_y - int(65 * scale) + arm_wave)], fill="#090d16", width=max(2, int(6 * scale)))
        draw.line([(char_cx + int(24 * scale), neck_y + int(16 * scale)), (char_cx + int(55 * scale), neck_y - int(25 * scale)), (char_cx + int(68 * scale), neck_y - int(65 * scale) - arm_wave)], fill="#090d16", width=max(2, int(6 * scale)))

        _draw_vector_star(draw, char_cx + int(55 * scale), head_y - int(55 * scale), int(18 * scale))
        _draw_vector_star(draw, char_cx - int(75 * scale), head_y - int(55 * scale), int(16 * scale))


def create_cover_image(story: dict[str, Any], output_dir: Path, height: int) -> Path:
    """Generate an original square/vertical-safe cover featuring the story character."""
    output_dir.mkdir(parents=True, exist_ok=True)
    width = int(round(height * 9 / 16 / 2) * 2)
    dark, accent, pale = PALETTES[0]
    base = _vertical_gradient((width, height), _hex(dark), _lerp_color(_hex(dark), (0, 0, 0), .45))
    image = _glow_blobs(base, accent, pale)
    image = _legibility_shade(image)
    draw = ImageDraw.Draw(image)
    margin = round(width * .085)
    chip_top, chip_bottom = round(height * .065), round(height * .13)
    draw.rounded_rectangle((margin, chip_top, width - margin, chip_bottom), radius=14, fill=accent)
    chip_font = _font(max(15, round(height * .018)), bold=True)
    chip_label = "CLIPLAB ORIGINAL STORY"
    label_box = draw.textbbox((0, 0), chip_label, font=chip_font)
    draw.text(
        ((width - (label_box[2] - label_box[0])) / 2, (chip_top + chip_bottom - (label_box[3] - label_box[1])) / 2 - label_box[1]),
        chip_label, font=chip_font, fill=dark,
    )
    # Speech bubble with title
    bubble_top = round(height * .16)
    bubble_bottom = round(height * .44)
    char_cx = width // 2
    char_cy = round(height * 0.74)
    char_scale = height * 0.00135
    _draw_speech_bubble(
        draw, (margin, bubble_top, width - margin, bubble_bottom),
        story["title"], _font(max(26, round(height * 0.046)), bold=True),
        (char_cx, round(height * 0.47)), bg="#ffffff", border=accent, text_color="#090d16",
    )
    # Action scene for cover
    draw_action_scene(draw, "triumph", char_cx, char_cy, char_scale, width, height, accent, pale, dark)

    bar_width = round(width * .35)
    draw.rounded_rectangle(
        ((width - bar_width) / 2, round(height * .78), (width + bar_width) / 2, round(height * .78) + max(4, round(height * .006))),
        radius=max(3, round(height * .003)), fill=accent,
    )
    _draw_centered(
        draw,
        (margin, round(height * .81), width - margin, round(height * .92)),
        story["hook"],
        _font(max(16, round(height * .022))),
        pale,
        spacing=round(height * .006),
        stroke=max(1, round(height * .0012)),
        stroke_fill="#0b0f14",
    )
    path = output_dir / "cover.png"
    image.save(path, optimize=True)
    return path


def render_scene_base(
    scene: dict[str, Any],
    index: int,
    total: int,
    width: int,
    unit_height: int,
) -> tuple[Image.Image, str, int, int, float, str, str, str]:
    """Draw everything static for a scene (background gradient, glows, counter, speech bubble, caption, dots)."""
    dark, accent, pale = PALETTES[(index - 1) % len(PALETTES)]
    base = _vertical_gradient((width, unit_height), _hex(dark), _lerp_color(_hex(dark), (0, 0, 0), .5))
    image = _glow_blobs(base, accent, pale)
    image = _legibility_shade(image)
    draw = ImageDraw.Draw(image)
    margin = round(width * .085)

    # Scene counter chip
    chip_top, chip_bottom = round(unit_height * .06), round(unit_height * .115)
    chip_font = _font(max(16, round(unit_height * .018)), bold=True)
    chip_label = f"STORY  ·  {index:02}/{total:02}"
    label_box = draw.textbbox((0, 0), chip_label, font=chip_font)
    chip_width = (label_box[2] - label_box[0]) + round(width * .07)
    draw.rounded_rectangle(
        ((width - chip_width) / 2, chip_top, (width + chip_width) / 2, chip_bottom),
        radius=round((chip_bottom - chip_top) / 2), fill=accent,
    )
    draw.text(
        ((width - (label_box[2] - label_box[0])) / 2, (chip_top + chip_bottom - (label_box[3] - label_box[1])) / 2 - label_box[1]),
        chip_label, font=chip_font, fill=dark,
    )

    # Speech bubble with on-screen scene text
    bubble_top = round(unit_height * .14)
    bubble_bottom = round(unit_height * .42)
    char_cx = width // 2
    char_cy = round(unit_height * 0.73)
    char_scale = unit_height * 0.00135

    _draw_speech_bubble(
        draw, (margin, bubble_top, width - margin, bubble_bottom),
        scene["on_screen_text"], _font(max(28, round(unit_height * 0.048)), bold=True),
        (char_cx, round(unit_height * 0.45)), bg="#ffffff", border=accent, text_color="#090d16",
    )

    # Accent bar + visual context prompt
    bar_width = round(width * .32)
    draw.rounded_rectangle(
        ((width - bar_width) / 2, round(unit_height * .77), (width + bar_width) / 2, round(unit_height * .77) + max(4, round(unit_height * .006))),
        radius=max(3, round(unit_height * .003)), fill=accent,
    )
    _draw_centered(
        draw, (margin, round(unit_height * .80), width - margin, round(unit_height * .90)), scene["visual_prompt"],
        _font(max(16, round(unit_height * .019))), pale, spacing=round(unit_height * .006),
        stroke=max(1, round(unit_height * .0011)), stroke_fill="#0b0f14",
    )
    _progress_dots(draw, (width, unit_height), index - 1, total, accent, pale)

    actions_order = ["explore", "craft", "campfire", "danger", "survive", "triumph"]
    action = scene.get("action") or actions_order[(index - 1) % len(actions_order)]

    return image, action, char_cx, char_cy, char_scale, accent, pale, dark


def render_scene_card_image(
    scene: dict[str, Any],
    index: int,
    total: int,
    width: int,
    unit_height: int,
    phase: float = 0.0,
) -> Image.Image:
    """Render a single high-resolution scene card at timestamp phase with animated doodle character and environment."""
    base, action, cx, cy, scale, accent, pale, dark = render_scene_base(scene, index, total, width, unit_height)
    frame = base.copy()
    draw = ImageDraw.Draw(frame)
    draw_action_scene(draw, action, cx, cy, scale, width, unit_height, accent, pale, dark, phase=phase)
    return frame


def create_scene_cards(
    story: dict[str, Any],
    output_dir: Path,
    height: int,
    *,
    oversample: int = CARD_OVERSAMPLE,
    scene_lengths: list[float] | None = None,
    fps: int = STORY_FPS,
) -> list[Path]:
    """Render scene cards at 2x: includes animated action character performing story actions with full environments."""
    unit_height = height * max(1, oversample)
    width = int(round(unit_height * 9 / 16 / 2) * 2)
    slides_dir = output_dir / "scenes"
    slides_dir.mkdir(parents=True, exist_ok=True)
    total = len(story["scenes"])
    paths: list[Path] = []

    for index, scene in enumerate(story["scenes"], start=1):
        base, action, cx, cy, scale, accent, pale, dark = render_scene_base(scene, index, total, width, unit_height)

        # 1. Save static card (phase=0.0)
        static_img = base.copy()
        draw = ImageDraw.Draw(static_img)
        draw_action_scene(draw, action, cx, cy, scale, width, unit_height, accent, pale, dark, phase=0.0)
        path = slides_dir / f"scene-{index:02}.png"
        static_img.save(path, optimize=True)
        paths.append(path)

        # 2. Render animated clip if scene_lengths provided
        if scene_lengths and len(scene_lengths) >= index:
            length = scene_lengths[index - 1]
            mp4_path = slides_dir / f"scene-{index:02}.mp4"
            num_frames = max(fps, int(round(length * fps)))
            cmd = [
                ffmpeg_executable(), "-y",
                "-f", "rawvideo",
                "-vcodec", "rawvideo",
                "-s", f"{width}x{unit_height}",
                "-pix_fmt", "rgb24",
                "-r", str(fps),
                "-i", "-",
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-pix_fmt", "yuv420p",
                str(mp4_path),
            ]
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for f in range(num_frames):
                    t = f / fps
                    frame = base.copy()
                    draw = ImageDraw.Draw(frame)
                    draw_action_scene(draw, action, cx, cy, scale, width, unit_height, accent, pale, dark, phase=t)
                    proc.stdin.write(frame.tobytes())
                proc.stdin.close()
                proc.wait()
            except Exception:
                if mp4_path.is_file():
                    mp4_path.unlink(missing_ok=True)

    return paths


def _clean_narration_text(text: str) -> str:
    """Preprocess narration for natural speech synthesis without glitches or symbol reading."""
    text = re.sub(r'[*_#>`~"\'«»]', ' ', text)
    text = re.sub(r'[\U00010000-\U0010ffff]', '', text)
    text = re.sub(r'\s+([,.:!?])', r'\1', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def synthesize_narration(text: str, language: str, output_file: Path, settings: Settings, log: Log) -> str:
    """Generate speech using ElevenLabs (if configured), Edge Neural (free studio voice), Piper, or eSpeak NG."""
    output_file.parent.mkdir(parents=True, exist_ok=True)
    clean_text = _clean_narration_text(text) or text
    text_file = output_file.with_suffix(".txt")
    text_file.write_text(clean_text, encoding="utf-8")
    voice_path = Path(settings.piper_voice_model) if settings.piper_voice_model else None
    engine: str | None = None

    # 0. Try ElevenLabs if user configured API key
    eleven_key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    if eleven_key:
        voice_id = os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM").strip()
        try:
            log("Озвучиваю через студийный ElevenLabs (Hollywood качество)…")
            res = requests.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                headers={"xi-api-key": eleven_key, "Content-Type": "application/json"},
                json={"text": clean_text, "model_id": "eleven_multilingual_v2"},
                timeout=25,
            )
            if res.status_code == 200 and len(res.content) > 1000:
                temp_mp3 = output_file.with_suffix(".eleven.mp3")
                temp_mp3.write_bytes(res.content)
                run_command([
                    ffmpeg_executable(), "-y", "-i", str(temp_mp3),
                    "-ac", "1", "-ar", "24000", str(output_file),
                ], log)
                temp_mp3.unlink(missing_ok=True)
                if output_file.is_file() and output_file.stat().st_size >= 1000:
                    engine = f"ElevenLabs ({voice_id})"
        except Exception as e:
            log(f"ElevenLabs недоступен ({e}). Пробую Edge Neural…")

    # 1. Try Studio-grade Edge Neural Voice (natural pleasant female voice actress)
    edge_tts_cmd: list[str] | None = None
    if shutil.which("edge-tts"):
        edge_tts_cmd = [shutil.which("edge-tts")]
    else:
        try:
            import edge_tts  # noqa: F401
            edge_tts_cmd = [sys.executable, "-m", "edge_tts"]
        except ImportError:
            pass

    if not engine and edge_tts_cmd:
        voice = os.getenv("VOICE_NAME", "").strip() or ("ru-RU-SvetlanaNeural" if language.startswith("ru") else "en-US-JennyNeural")
        temp_mp3 = output_file.with_suffix(".edge.mp3")
        try:
            log(f"Озвучиваю приятным женским нейроголосом Edge Neural ({voice})…")
            cmd = [*edge_tts_cmd, "--voice", voice, "--rate=+0%", "--text", clean_text, "--write-media", str(temp_mp3)]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if res.returncode == 0 and temp_mp3.is_file() and temp_mp3.stat().st_size > 500:
                run_command([
                    ffmpeg_executable(), "-y", "-i", str(temp_mp3),
                    "-af", "highpass=f=75,lowpass=f=13000,equalizer=f=250:width_type=o:w=1:g=2,volume=1.1",
                    "-ac", "1", "-ar", "24000", str(output_file),
                ], log)
                if output_file.is_file() and output_file.stat().st_size >= 500:
                    engine = f"Edge Neural Voice ({voice})"
        except Exception as e:
            log(f"Студийный Edge Neural недоступен ({e}). Пробую локальный Piper…")
        finally:
            if temp_mp3.is_file():
                temp_mp3.unlink(missing_ok=True)

    # 2. Try Local Piper Neural Voice
    piper = shutil.which("piper")
    if not engine and piper:
        if not voice_path or not voice_path.is_file():
            found = False
            for candidate in [
                Path("/data/voices/ru_RU-irina-medium.onnx"),
                Path("./data/voices/ru_RU-irina-medium.onnx"),
                Path("data/voices/ru_RU-irina-medium.onnx"),
                Path("/app/voices/ru_RU-irina-medium.onnx"),
                Path("/data/voices/ru_RU-dmitri-medium.onnx"),
                Path("./data/voices/ru_RU-dmitri-medium.onnx"),
                Path("data/voices/ru_RU-dmitri-medium.onnx"),
                Path("/app/voices/ru_RU-dmitri-medium.onnx"),
            ]:
                if candidate.is_file():
                    voice_path = candidate
                    found = True
                    break
            if not found:
                log(f"Файл Piper-модели не найден по пути '{voice_path or 'data/voices'}'. Переключаюсь на локальный eSpeak NG…")

        if voice_path and voice_path.is_file():
            command = [piper, "--model", str(voice_path), "--output_file", str(output_file), "--length-scale", "1.0"]
            if settings.piper_speaker:
                command.extend(["--speaker", settings.piper_speaker])
            log(f"Озвучиваю локальной нейросетью Piper ({voice_path.name})…")
            try:
                process = subprocess.run(command, input=text, text=True, capture_output=True, check=False)
                if process.returncode != 0 or not output_file.is_file() or output_file.stat().st_size < 300:
                    err_msg = (process.stderr or process.stdout or "").strip()[-300:]
                    log(f"Piper не смог создать аудио ({err_msg or 'код ' + str(process.returncode)}). Переключаюсь на eSpeak NG…")
                else:
                    # Apply studio radio warmth filter to Piper
                    enhanced = output_file.with_suffix(".enhanced.wav")
                    try:
                        run_command([
                            ffmpeg_executable(), "-y", "-i", str(output_file),
                            "-af", "highpass=f=80,equalizer=f=260:width_type=o:w=1:g=2.5,equalizer=f=3200:width_type=o:w=1:g=2,volume=1.15",
                            "-ac", "1", "-ar", "24000", str(enhanced),
                        ], log)
                        if enhanced.is_file() and enhanced.stat().st_size >= 500:
                            enhanced.replace(output_file)
                    except Exception:
                        pass
                    engine = f"Piper ({voice_path.stem})"
            except Exception as error:
                log(f"Ошибка запуска Piper ({error}). Переключаюсь на eSpeak NG…")

    # 3. Fallback: eSpeak NG with voice warming filter
    if not engine:
        espeak = shutil.which("espeak-ng") or shutil.which("espeak")
        if espeak:
            voice = "ru" if language == "ru" else "en-us"
            command = [espeak, "-v", voice, "-s", "140", "-p", "48", "-g", "5", "-w", str(output_file), "-f", str(text_file)]
            log("Озвучиваю через локальный eSpeak NG (для студийного звука подключите Piper или Edge Neural)…")
            try:
                run_command(command, log)
                if output_file.is_file() and output_file.stat().st_size >= 300:
                    engine = "eSpeak NG (локальный fallback)"
            except Exception as error:
                log(f"eSpeak NG завершился с ошибкой: {error}")

    if not engine or not output_file.is_file() or output_file.stat().st_size < 300:
        seconds = max(2.0, len(text.split()) / 2.0)
        log("Piper/eSpeak не найдены: создаю тихую дорожку.")
        run_command([
            ffmpeg_executable(), "-y", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono",
            "-t", f"{seconds:.2f}", "-c:a", "pcm_s16le", str(output_file),
        ], log)
        engine = "Тихая дорожка — синтезатор речи не найден"

    return engine


# --- animated assembly ------------------------------------------------------


def _scene_timeline(story: dict[str, Any], duration: float, fade: float, fps: int) -> tuple[list[Word], list[float]]:
    """Word timings plus per-scene lengths on the finished crossfaded timeline.

    Each scene is lengthened by its share of the crossfade overlap, so the final
    video lasts about as long as the narration instead of shrinking by
    (scenes - 1) * fade. Word cursors advance by scene_length - fade to match.
    """
    scene_tokens = [scene["narration"].split() for scene in story["scenes"]]
    all_count = sum(len(tokens) for tokens in scene_tokens) or 1
    count = len(scene_tokens)
    fade_share = fade * (count - 1) / count if count else 0.0
    lengths: list[float] = []
    for tokens in scene_tokens:
        raw = max(2.8, duration * len(tokens) / all_count) + fade_share
        lengths.append(round(raw * fps) / fps)
    words: list[Word] = []
    cursor = 0.0
    for tokens, scene_length in zip(scene_tokens, lengths):
        step = scene_length / max(1, len(tokens))
        for index, token in enumerate(tokens):
            words.append(Word(cursor + index * step, cursor + (index + 1) * step * .92, token))
        cursor += scene_length - fade
    return words, lengths


def build_story_filtergraph(
    scene_lengths: list[float],
    width: int,
    height: int,
    *,
    fade: float = CROSSFADE_SECONDS,
    fps: int = STORY_FPS,
    zoom: float = KEN_BURNS_ZOOM,
    subtitle_path: str | None = None,
    is_animated: bool = False,
) -> str:
    """Ken Burns zoom per card, crossfades between scenes, optional burned captions.

    Scene cards are rendered at 2x size; zoompan crops the output window from the
    oversized source, which is the standard trick against zoompan pixel jitter.
    """
    branches: list[str] = []
    for index, length in enumerate(scene_lengths):
        frames = max(fps, int(round(length * fps)))
        if index % 2 == 0:
            zoom_expr = f"1+{zoom}*on/{frames}"
        else:
            zoom_expr = f"1+{zoom}-{zoom}*on/{frames}"
        d_param = "d=1" if is_animated else f"d={frames}"
        branches.append(
            f"[{index}:v]zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"{d_param}:s={width}x{height}:fps={fps},format=yuv420p,setsar=1,settb=AVTB[v{index}]"
        )
    current = "v0"
    elapsed = scene_lengths[0] if scene_lengths else 0.0
    for index in range(1, len(scene_lengths)):
        offset = elapsed - fade
        branches.append(
            f"[{current}][v{index}]xfade=transition=fade:duration={fade:.3f}:offset={max(0.0, offset):.3f}[x{index}]"
        )
        current = f"x{index}"
        elapsed = offset + scene_lengths[index]
    if subtitle_path:
        branches.append(f"[{current}]subtitles=filename='{subtitle_path}'[vout]")
    else:
        branches.append(f"[{current}]format=yuv420p[vout]")
    return ";".join(branches)


def _generate_background_track(output_wav: Path, duration: float, style: str, log: Log) -> bool:
    """Generate a soft procedural lofi/ambient backing track with ffmpeg lavfi."""
    try:
        dur = f"{max(3.0, duration + 1.0):.2f}"
        if style == "ambient":
            filter_spec = (
                "[0:a]lowpass=f=400,volume=0.08[n];"
                "[1:a]volume=0.05[b];"
                "[2:a]volume=0.03[m];"
                "[n][b][m]amix=inputs=3:duration=first[out]"
            )
            command = [
                ffmpeg_executable(), "-y",
                "-f", "lavfi", "-i", f"anoisesrc=d={dur}:c=pink:r=44100:a=0.006",
                "-f", "lavfi", "-i", f"sine=f=110.00:d={dur}",
                "-f", "lavfi", "-i", f"sine=f=164.81:d={dur}",
                "-filter_complex", filter_spec,
                "-map", "[out]", "-t", dur, str(output_wav),
            ]
        else:
            filter_spec = (
                "[0:a]lowpass=f=500,volume=0.10[n];"
                "[1:a]volume=0.06[b];"
                "[2:a]volume=0.04[m];"
                "[n][b][m]amix=inputs=3:duration=first[out]"
            )
            command = [
                ffmpeg_executable(), "-y",
                "-f", "lavfi", "-i", f"anoisesrc=d={dur}:c=pink:r=44100:a=0.008",
                "-f", "lavfi", "-i", f"sine=f=130.81:d={dur}",
                "-f", "lavfi", "-i", f"sine=f=196.00:d={dur}",
                "-filter_complex", filter_spec,
                "-map", "[out]", "-t", dur, str(output_wav),
            ]
        run_command(command, log)
        return output_wav.is_file() and output_wav.stat().st_size > 1000
    except Exception as error:
        log(f"Фоновая музыка пропущена ({error}).")
        return False


def render_story(story: dict[str, Any], job: dict[str, Any], settings: Settings, output_dir: Path, log: Log) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    height = job["render_height"]
    width = int(round(height * 9 / 16 / 2) * 2)
    narration = " ".join(scene["narration"] for scene in story["scenes"])
    voice_file = output_dir / "narration.wav"
    voice_engine = synthesize_narration(narration, job["language"], voice_file, settings, log)
    audio_duration = probe_duration(voice_file, log)
    words, scene_lengths = _scene_timeline(story, audio_duration, CROSSFADE_SECONDS, STORY_FPS)
    cover = create_cover_image(story, output_dir, height)
    cards = create_scene_cards(story, output_dir, height, scene_lengths=scene_lengths, fps=STORY_FPS)
    srt_file = output_dir / "story.srt"
    ass_file = output_dir / "story.ass"
    write_captions(words, 0, width, height, srt_file, ass_file)
    subtitle = str(ass_file).replace("\\", "\\\\").replace(":", "\\:").replace("'", r"\'")

    anim_cards = [c.with_suffix(".mp4") for c in cards]
    use_anim = all(a.is_file() and a.stat().st_size > 1000 for a in anim_cards)
    input_cards = anim_cards if use_anim else cards
    if use_anim:
        log("Оживляю кадры: применяю покадровую stickman-анимацию персонажей и сцен…")

    graph = build_story_filtergraph(scene_lengths, width, height, subtitle_path=subtitle, is_animated=use_anim, fps=STORY_FPS)
    output_video = output_dir / "story-reel.mp4"
    audio_index = len(input_cards)
    fade_out_start = max(0.0, audio_duration - 0.8)

    bg_music_style = job.get("background_music")
    bgm_file = output_dir / "bgm.wav"
    has_bgm = bg_music_style in ("lofi", "ambient") and _generate_background_track(bgm_file, audio_duration, bg_music_style, log)

    if has_bgm:
        bgm_index = audio_index + 1
        graph += (
            f";[{audio_index}:a]aresample=44100,afade=t=in:st=0:d=0.25,"
            f"afade=t=out:st={fade_out_start:.3f}:d=0.8[voice];"
            f"[{bgm_index}:a]afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_start:.3f}:d=1.0,volume=0.15[bgm];"
            f"[voice][bgm]amix=inputs=2:weights=1.0 0.15:duration=first[aout]"
        )
    else:
        graph += (
            f";[{audio_index}:a]aresample=44100,afade=t=in:st=0:d=0.25,"
            f"afade=t=out:st={fade_out_start:.3f}:d=0.8[aout]"
        )

    broll_files = sorted([
        p for p in settings.broll_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm")
    ]) if settings.broll_dir.is_dir() else []

    if broll_files:
        broll_choice = broll_files[hash(story.get("title", "")) % len(broll_files)]
        log(f"Использую живой фоновый видеоряд B-Roll: {broll_choice.name}…")
        broll_graph = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
            f"eq=contrast=1.05:brightness=-0.08:saturation=1.1,subtitles=filename='{subtitle}'[vout]"
        )
        audio_index = 1
        fade_out_start = max(0.0, audio_duration - 0.8)
        if has_bgm:
            bgm_index = 2
            broll_graph += (
                f";[{audio_index}:a]aresample=44100,afade=t=in:st=0:d=0.25,"
                f"afade=t=out:st={fade_out_start:.3f}:d=0.8[voice];"
                f"[{bgm_index}:a]afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_start:.3f}:d=1.0,volume=0.15[bgm];"
                f"[voice][bgm]amix=inputs=2:weights=1.0 0.15:duration=first[aout]"
            )
        else:
            broll_graph += (
                f";[{audio_index}:a]aresample=44100,afade=t=in:st=0:d=0.25,"
                f"afade=t=out:st={fade_out_start:.3f}:d=0.8[aout]"
            )
        command = [
            ffmpeg_executable(), "-y",
            "-stream_loop", "-1", "-i", str(broll_choice), "-t", f"{audio_duration:.3f}",
            "-i", str(voice_file),
        ]
        if has_bgm:
            command.extend(["-i", str(bgm_file)])
        command.extend([
            "-filter_complex", broll_graph, "-map", "[vout]", "-map", "[aout]", "-shortest",
            "-threads", str(settings.ffmpeg_threads), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-profile:v", "high", "-level:v", "4.0",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(output_video),
        ])
        log("Рендерю полноценное живое видео с B-Roll видеорядом и динамическими субтитрами…")
        run_command(command, log)
    else:
        command = [ffmpeg_executable(), "-y"]
        for card in input_cards:
            command.extend(["-i", str(card)])
        command.extend(["-i", str(voice_file)])
        if has_bgm:
            command.extend(["-i", str(bgm_file)])
        command.extend([
            "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]", "-shortest",
            "-threads", str(settings.ffmpeg_threads), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-profile:v", "high", "-level:v", "4.0",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(output_video),
        ])
        log("Собираю анимированный Story Reel: плавный зум карточек, переходы и вшитые субтитры…")
        run_command(command, log)
    if not output_video.is_file() or output_video.stat().st_size < 1024:
        raise PipelineError("Не удалось собрать итоговый Story Reel.")
    return {
        "video": output_video.name,
        "subtitles": srt_file.name,
        "audio": voice_file.name,
        "thumbnail": cover.name,
        "duration": round(audio_duration, 2),
        "voice_engine": voice_engine,
    }


def write_content_pack(story: dict[str, Any], story_render: dict[str, Any], target: Path) -> None:
    hashtag_line = " ".join(story["hashtags"])
    titles = "\n".join(f"{index}. {item}" for index, item in enumerate(story.get("titles", [story["title"]]), start=1))
    captions = story.get("platform_captions", {})
    body = f"""TITLE OPTIONS
{titles}

HOOK
{story['hook']}

DESCRIPTION
{story['description']}

YOUTUBE SHORTS CAPTION
{captions.get('youtube_shorts', story['description'])}

TIKTOK CAPTION
{captions.get('tiktok', story['description'])}

INSTAGRAM REELS CAPTION
{captions.get('instagram_reels', story['description'])}

HASHTAGS
{hashtag_line}

DISCLOSURE
{story['disclosure']}

VOICE
{story_render['voice_engine']}

SCENES
"""
    for index, scene in enumerate(story["scenes"], start=1):
        body += f"\n{index}. {scene['on_screen_text']}\n{scene['narration']}\n"
    target.write_text(body, encoding="utf-8")


def run_story_pipeline(job: dict[str, Any], settings: Settings, log: Log) -> dict[str, Any]:
    job_dir = settings.jobs_dir / job["id"]
    output_dir = job_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    script = generate_script(job, settings, log)
    write_json(job_dir / "story-script.json", script)
    render = render_story(script, job, settings, output_dir, log)
    pack_file = output_dir / "content-pack.txt"
    write_content_pack(script, render, pack_file)
    result = {**script, **render, "content_pack": pack_file.name}
    write_json(output_dir / "story.json", result)
    log("Story Reel готов: видео, SRT, аудио и пакет текста для публикации сохранены локально.")
    return result
