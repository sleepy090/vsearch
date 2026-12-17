from __future__ import annotations

import argparse
import re
import sys

from rich.console import Console

from . import config, marathons, series, watchlist
from .api import (
    GENRE_TAGS,
    TAG_FEEDS,
    Rutube,
    RutubeError,
    search_cached,
    staged_search,
    tag_feed_cached,
    to_display_items,
)
from .cache import Cache
from .display import (
    banner,
    format_duration,
    format_views,
    show_detail,
    show_info_card,
    show_stats_table,
    show_tmdb_detail,
)
from .movies import is_movie, parse_description, title_year
from .player import open_browser, play, player_hint
from .scoring import is_bad_result
from .selector import confirm, prompt_rating, select

SEARCH_TTL = 6 * 3600

console = Console()

MENU_ITEMS = [
    ("search", "Поиск фильма"),
    ("new", "Новинки"),
    ("marathon", "Марафоны"),
    ("watchlist", "Список фильмов"),
    ("series", "Сериалы"),
    ("queue", "Очередь марафонов"),
    ("exit", "Выход"),
]


def _prompt(text: str = "") -> str:
    try:
        return input(text).strip()
    except (EOFError, KeyboardInterrupt):
        console.print("\n[dim]пока![/dim]")
        raise SystemExit(0)


def _collect(query, sort, pages, ttl=SEARCH_TTL):
    """Сбор фильмов по запросу с эвристикой."""
    from .movies import is_movie

    api = Rutube()
    cache = Cache(ttl=ttl)
    seen = {}
    for page in range(1, pages + 1):
        from .api import search_cached

        data = search_cached(
            api, cache, query, sort=sort, page=page, per_page=30, duration="long"
        )
        for item in data.get("results", []):
            if is_movie(item):
                seen[item["id"]] = item
        if not data.get("has_next"):
            break
    return list(seen.values())


def _movie_subline(m):
    parsed = parse_description(m.get("description", ""))
    year = parsed["year"] or title_year(m.get("title"))
    parts = []
    if year:
        parts.append(str(year))
    parts.append(format_duration(m.get("duration")))
    views = format_views(m.get("hits"))
    if views != "0":
        parts.append(f"{views} просмотров")
    author = m.get("author")
    if isinstance(author, dict):
        author = author.get("name")
    if author:
        parts.append(str(author))
    return " · ".join(parts)


def _selection_loop(movies):
    """Интерактивный выбор фильма из списка. Стрелки + Enter, горячие клавиши."""
    while True:
        item, action = select(
            movies,
            title=f"Найдено: {len(movies)}",
            line=lambda m: m.get("title", ""),
            subline=_movie_subline,
            enter_help="смотреть",
            keys={"i": "детали", "o": "браузер", "a": "в список"},
        )
        if item is None:
            return
        if action in ("watch", "enter"):
            _do_watch([item["video_url"]], title=item.get("title"))
        elif action == "open":
            open_browser(item["video_url"])
        elif action == "add":
            _add_to_watchlist(item)
        elif action == "i":
            show_detail(console, item)
            _detail_actions(item)


def _detail_actions(movie):
    """Подменю действий после просмотра деталей."""
    actions = [
        ("watch", "Смотреть в mpv"),
        ("open", "Открыть в браузере"),
        ("add", "Добавить в список"),
        ("back", "Назад"),
    ]
    item, action = select(
        actions,
        title="Действия",
        line=lambda a: a[1],
        enter_help="выполнить",
        keys={"w": "смотреть", "o": "браузер", "a": "в список"},
    )
    if item is None or action == "back" or item[0] == "back":
        return
    name = item[0]
    if name == "watch":
        _do_watch([movie["video_url"]], title=movie.get("title"))
    elif name == "open":
        open_browser(movie["video_url"])
    elif name == "add":
        _add_to_watchlist(movie)


def _add_to_watchlist(movie):
    title = movie.get("title", "")
    if not title:
        return
    if title.startswith("VK Video"):
        return
    added = watchlist.add_movies(title)
    if added:
        console.print(f"[green]добавлено в список: {title}[/green]")
    else:
        console.print("[yellow]уже в списке[/yellow]")


def _do_watch(urls, title=None):
    method = play(urls)
    if method == "mpv":
        console.print(f"[green]mpv запущен: {title or urls[0]}[/green]")
        return True
    if method == "browser":
        console.print("[green]открыто в браузере[/green]")
        return True
    console.print("[yellow]плеер не найден[/yellow]")
    return False


def _search_and_select(query, strict=True):
    api = Rutube()
    cache = Cache(ttl=SEARCH_TTL)
    meta = config.load_titles().get(query.strip().lower())
    show_info_card(console, query, meta)
    try:
        movies = staged_search(api, cache, query, strict=strict, pages=2)
    except RutubeError as exc:
        console.print(f"[red]{exc}[/red]")
        return
    items = to_display_items(movies)
    if not items:
        console.print(f"[yellow]ничего не нашлось: {query}[/yellow]")
        return
    if config.load_settings().get("auto_select", True) and len(items) == 1:
        console.print(f"[green]автовыбор: {items[0]['title']}[/green]")
        _do_watch([items[0]["video_url"]], title=items[0]["title"])
        return
    _selection_loop(items)


def _list_franchises(franchises):
    console.print("[bold]Марафоны:[/bold]")
    for i, fr in enumerate(franchises, 1):
        console.print(f"{i:>2}. {fr['name']}")
    console.print("[dim]N — выбрать · q — назад[/dim]")


def cmd_search(query):
    _search_and_select(query)
    return 0


def _new_tmdb_subline(m):
    parts = []
    if m.get("year"):
        parts.append(str(m["year"]))
    if m.get("vote_count"):
        parts.append(f"{m['vote_average']:.1f}/10")
    ov = " ".join(str(m.get("overview", "") or "").split())
    if ov:
        parts.append(ov[:100] + ("…" if len(ov) > 100 else ""))
    return " · ".join(parts)


def _new_tmdb_loop(items, feed_label):
    while True:
        item, action = select(
            items,
            title=f"Новинки · TMDB · {feed_label}",
            line=lambda m: f"{m['title']}"
            + (f" ({m['year']})" if m.get("year") else ""),
            subline=_new_tmdb_subline,
            enter_help="искать на Rutube и смотреть",
            keys={"i": "детали"},
        )
        if item is None:
            return
        if action == "i":
            show_tmdb_detail(console, item)
            continue
        title = item.get("title") or ""
        if not title:
            continue
        console.print(f"[bold]{title}[/bold] — ищу на Rutube…")
        _search_and_select(title, strict=True)
        return


def _new_tmdb(source=None):
    from . import tmdb

    if source and source in tmdb.FEEDS:
        feed = tmdb.FEEDS[source]
    else:
        feed = "now_playing"
    cache = Cache(ttl=12 * 3600)
    client = tmdb.Tmdb()
    try:
        movies = tmdb.fetch_movies(cache, client, feed, page=1, limit=12)
    except tmdb.TmdbError as exc:
        console.print(f"[red]{exc}[/red]")
        console.print("[dim]фолбэк на новинки по Rutube…[/dim]")
        return _new_rutube()
    if not movies and feed != "popular":
        console.print("[dim]по TMDB пусто, пробую популярные…[/dim]")
        try:
            movies = tmdb.fetch_movies(cache, client, "popular", page=1, limit=12)
        except tmdb.TmdbError:
            movies = []
    if not movies:
        console.print("[yellow]новинок не нашлось[/yellow]")
        return
    _new_tmdb_loop(movies, tmdb.FEED_LABELS.get(feed, feed))


def _is_series_title(title: str) -> bool:
    """Отсечь серии/сезоны из курируемых лент «Новинки»."""
    t = str(title or "").lower()
    if "сериал" in t:
        return True
    if re.search(r"\b\d+\s+сери[яе]", t):
        return True
    if re.search(r"\b\d+\s+сезон", t):
        return True
    if re.search(r"\b(?:series|episode|s\d+\s*е?\d+)\b", t):
        return True
    return False


def _filter_new_items(raw_items: list[dict], require_year: bool = True) -> list[dict]:
    """Отфильтровать и дедуплицировать кандидатов новинок."""
    seen_ids = set()
    keep = []
    for item in raw_items:
        iid = item.get("id")
        if iid in seen_ids:
            continue
        if not is_movie(item):
            continue
        if is_bad_result(item.get("title", ""), query="", strict=True):
            continue
        title = item.get("title") or ""
        parsed = parse_description(item.get("description") or "")
        has_year_signal = bool(title_year(title)) or bool(
            parsed.get("year") and parsed.get("genres")
        )
        if require_year and not has_year_signal:
            continue
        seen_ids.add(iid)
        keep.append(item)
    ordered = sorted(
        keep,
        key=lambda m: (m.get("publication_ts") or "") or "",
        reverse=True,
    )
    unique = []
    keys = set()
    for m in ordered:
        k = _title_key(m.get("title") or "")
        if k in keys:
            continue
        keys.add(k)
        unique.append(m)
    return unique


def _title_key(text: str) -> str:
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


def _new_rutube(api=None, cache=None, limit=20, source=None):
    """Новинки по Rutube из курируемых тегов (без TMDB-ключа)."""
    api = api or Rutube()
    cache = cache or Cache(ttl=SEARCH_TTL)
    tag_id = None
    if source and source in TAG_FEEDS:
        tag_id = TAG_FEEDS[source]
    elif source and source in GENRE_TAGS:
        tag_id = GENRE_TAGS[source]
    else:
        tag_id = TAG_FEEDS["new"]

    raw = []
    try:
        raw = tag_feed_cached(api, cache, tag_id, pages=2)
    except RutubeError as exc:
        console.print(f"[red]{exc}[/red]")
        return
    raw = [m for m in raw if not _is_series_title(m.get("title", ""))]
    unique = _filter_new_items(raw, require_year=False)
    movies = to_display_items(unique[: limit * 3])[:limit]
    if not movies:
        console.print("[yellow]новинок не нашлось[/yellow]")
        return
    _selection_loop(movies)


def cmd_new(source=None):
    if source == "rutube":
        return _new_rutube()
    if source in GENRE_TAGS:
        return _new_rutube(source=source)
    if source in TAG_FEEDS:
        return _new_rutube(source=source)
    if config.load_settings().get("tmdb_api_key", "").strip():
        return _new_tmdb(source)
    if source:
        console.print(
            f"[dim]TMDB-ключ не задан — источник {source} недоступен. "
            "Новинки по курируемым тегам Rutube.[/dim]"
        )
    return _new_rutube()


def cmd_watch(target):
    if target.startswith("http"):
        _do_watch([target])
    else:
        _search_and_select(target)


def _pick_franchise(name):
    franchises = marathons.load_franchises()
    if not name:
        item, _ = select(
            franchises,
            title="Марафоны",
            line=lambda fr: fr["name"],
            subline=lambda fr: f"{len(fr.get('parts', []))} частей"
            if fr.get("parts")
            else "по порядку выпуска",
            enter_help="открыть",
        )
        return item
    fr = next((f for f in franchises if f["name"].lower() == name.lower()), None)
    if fr is None:
        console.print(f"[red]нет франшизы «{name}»[/red]")
        return None
    return fr


def cmd_marathon(name=None, watch=False):
    fr = _pick_franchise(name)
    if fr is None:
        return
    console.print(f"[bold]{fr['name']}[/bold] — ищу на Rutube…")
    try:
        episodes = marathons.build_marathon(fr)
    except RutubeError as exc:
        console.print(f"[red]{exc}[/red]")
        return
    if not episodes:
        console.print("[yellow]ничего не собралось[/yellow]")
        return
    total = sum(int(m.get("duration") or 0) for m in episodes)
    console.print(
        f"[bold]{fr['name']}[/bold] · {len(episodes)} фильмов · "
        f"общий хронометраж [cyan]{format_duration(total)}[/cyan]"
    )
    if fr.get("parts"):
        missing = marathons.unmatched_parts(fr)
        if missing:
            console.print(f"[dim]не нашлось на Rutube: {', '.join(missing)}[/dim]")
    if watch:
        _do_watch([m["video_url"] for m in episodes])
        return
    _selection_loop(episodes)


def cmd_marathon_queue():
    q = marathons.queue_active()
    if not q:
        console.print("[yellow]очередь пуста[/yellow]")
        return
    enriched = []
    for item in q:
        fr = next(
            (f for f in marathons.load_franchises() if f["name"].lower() == item["title"].lower()),
            None,
        )
        enriched.append({**item, "parts": fr.get("parts", []) if fr else []})

    def sub(item):
        idx = int(item.get("current_index", 0))
        parts = item.get("parts", [])
        if idx < len(parts):
            return f"часть {idx + 1}/{len(parts)} · {parts[idx]}"
        return "завершён"

    while True:
        item, action = select(
            enriched,
            title="Очередь марафонов",
            line=lambda m: m["title"],
            subline=sub,
            enter_help="играть часть",
            keys={"n": "следующая", "d": "завершить"},
        )
        if item is None:
            return
        if action == "next":
            cmd_marathon_next()
            return
        if action == "done":
            num = enriched.index(item) + 1
            if marathons.queue_finish(num):
                console.print("[green]марафон завершён[/green]")
            q = marathons.queue_active()
            enriched = [
                {**x, "parts": next(
                    (f.get("parts", []) for f in marathons.load_franchises()
                     if f["name"].lower() == x["title"].lower()),
                    [],
                )}
                for x in q
            ]
            if not enriched:
                return
            continue
        _play_queue_item(enriched.index(item) + 1)
        return


def _play_queue_item(num):
    active = marathons.queue_active()
    if not 1 <= num <= len(active):
        console.print("[red]нет такого номера[/red]")
        return
    item = active[num - 1]
    fr = next(
        (f for f in marathons.load_franchises() if f["name"].lower() == item["title"].lower()),
        None,
    )
    if fr is None:
        console.print(f"[red]франшиза «{item['title']}» не найдена[/red]")
        return
    parts = fr.get("parts", [])
    idx = int(item.get("current_index", 0))
    if idx >= len(parts):
        console.print("[yellow]марафон уже завершён[/yellow]")
        return
    console.print(f"[bold]{item['title']}[/bold] · часть {idx + 1}/{len(parts)}")
    _search_and_select(parts[idx], strict=not marathons.is_series_query(parts[idx]))
    _ask_advance_queue(item["title"])


def _ask_advance_queue(title):
    if not confirm("Отметить часть просмотренной?"):
        return
    entry, done = marathons.queue_advance()
    if done:
        console.print(f"[green]марафон завершён: {entry['title']}[/green]")
        rating = prompt_rating("Оценка 1-10, Enter пропустить: ")
        if rating:
            entry["rating"] = rating
            marathons.queue_save(marathons.queue_load())
    else:
        console.print("[green]следующая часть в очереди[/green]")


def cmd_marathon_next():
    cur = marathons.queue_next_part()
    if cur is None:
        console.print("[yellow]очередь пуста или завершена[/yellow]")
        return
    item, fr, part, idx = cur["item"], cur["franchise"], cur["part"], cur["index"]
    parts = fr.get("parts", [])
    console.print(f"[bold]{item['title']}[/bold] · часть {idx + 1}/{len(parts)}: {part}")
    _search_and_select(part, strict=not marathons.is_series_query(part))
    _ask_advance_queue(item["title"])


def cmd_marathon_add(name):
    fr = _pick_franchise(name)
    if fr is None:
        return
    if marathons.queue_add(fr["name"], fr.get("category", "Другое")):
        console.print(f"[green]марафон в очереди: {fr['name']}[/green]")
    else:
        console.print("[yellow]уже в очереди[/yellow]")


def cmd_watchlist_list():
    items = watchlist.unwatched()
    if not items:
        console.print("[yellow]список пуст. vsearch list add «Фильм»[/yellow]")
        return
    while True:
        item, action = select(
            items,
            title="Список фильмов",
            line=lambda m: m["title"],
            subline=lambda m: f"добавлен {m.get('added_at', '')} · оценка {m.get('rating') or '—'}",
            enter_help="смотреть",
            keys={"d": "просмотрено"},
        )
        if item is None:
            return
        num = items.index(item) + 1
        if action == "done":
            title = watchlist.mark_done(num)
            if title:
                console.print(f"[green]просмотрено: {title}[/green]")
                rating = prompt_rating("Оценка 1-10, Enter пропустить: ")
                if rating:
                    watchlist.save(watchlist.load())
            items = watchlist.unwatched()
            if not items:
                return
            continue
        _play_watchlist_item(num)
        return


def _play_watchlist_item(num):
    items = watchlist.unwatched()
    if not 1 <= num <= len(items):
        console.print("[red]нет такого номера[/red]")
        return
    title = items[num - 1]["title"]
    console.print(f"[bold]{title}[/bold]")
    _search_and_select(title)
    if confirm("Отметить просмотренным?"):
        title2 = watchlist.mark_done(num)
        if title2:
            console.print(f"[green]просмотрено: {title2}[/green]")


def cmd_watchlist_next():
    items = watchlist.unwatched()
    if not items:
        console.print("[yellow]список пуст[/yellow]")
        return
    _play_watchlist_item(1)


def cmd_watchlist_add(raw):
    if not raw:
        console.print('[red]пример: vsearch list add "Нечто / Матрица"[/red]')
        return
    added = watchlist.add_movies(raw)
    console.print(f"[green]добавлено: {added}[/green]")


def cmd_watchlist_done(num):
    title = watchlist.mark_done(num)
    if title:
        console.print(f"[green]просмотрено: {title}[/green]")
    else:
        console.print("[red]нет такого номера[/red]")


def cmd_watchlist_rate(num, rating):
    if not 1 <= int(rating) <= 10:
        console.print("[red]оценка 1-10[/red]")
        return
    title = watchlist.rate(num, int(rating))
    if title:
        console.print(f"[green]{title} — {rating}/10[/green]")
    else:
        console.print("[red]нет такого номера в истории[/red]")


def cmd_watchlist_history():
    items = watchlist.watched()
    if not items:
        console.print("[yellow]пока пусто[/yellow]")
        return
    while True:
        item, action = select(
            items,
            title=f"История · {len(items)} просмотрено",
            line=lambda m: m["title"],
            subline=lambda m: f"оценка {m.get('rating') or '—'} · {m.get('watched_at', '—')}",
            enter_help="изменить оценку",
        )
        if item is None:
            return
        num = items.index(item) + 1
        rating = prompt_rating(f"Оценка для {item['title']} (1-10): ")
        if rating:
            cmd_watchlist_rate(num, rating)
        return


def cmd_watchlist_stats():
    show_stats_table(console, watchlist.stats())


def cmd_series_list():
    items = series.load()
    if not items:
        console.print('[yellow]сериалов нет. vsearch series add «Название»[/yellow]')
        return
    while True:
        item, action = select(
            items,
            title="Сериалы",
            line=lambda m: m["title"],
            subline=lambda m: f"{m.get('season', 1)} сезон {m.get('episode', 1)} серия · просмотрено {m.get('watched', 0)}",
            enter_help="следующая серия",
        )
        if item is None:
            return
        _play_series_num(items.index(item) + 1)
        return


def _play_series_num(num):
    res = series.query_for_index(num)
    if res is None:
        console.print("[red]нет такого номера[/red]")
        return
    title, query = res
    console.print(f"[bold]{title}[/bold] — ищу: {query}")
    _search_and_select(query, strict=False)
    if confirm("Отметить серию просмотренной?", default=True):
        series.mark_done(title)
        console.print("[green]прогресс обновлён[/green]")


def cmd_series_next():
    res = series.next_query()
    if res is None:
        console.print("[yellow]сериалов нет[/yellow]")
        return
    _play_series_num(1)


def cmd_series_add(raw, season=1, episode=1):
    if not raw:
        console.print('[red]пример: vsearch series add «Во все тяжкие» [сезон] [серия][/red]')
        return
    if series.add(raw, season, episode):
        console.print(f"[green]добавлен: {raw} — {season} сезон {episode} серия[/green]")
    else:
        console.print("[yellow]уже есть[/yellow]")


def cmd_series_set(raw, season, episode):
    title = series.set_progress(raw, season, episode)
    if title:
        console.print(f"[green]{title} — {season} сезон {episode} серия[/green]")
    else:
        console.print("[red]сериал не найден[/red]")


def cmd_series_done(raw):
    title = series.mark_done(raw)
    if title:
        console.print(f"[green]отмечено: {title}[/green]")
    else:
        console.print("[red]сериал не найден[/red]")


def cmd_series_del(raw):
    title = series.remove(raw)
    if title:
        console.print(f"[green]удалён: {title}[/green]")
    else:
        console.print("[red]сериал не найден[/red]")


def cmd_player_status():
    s = config.load_settings()
    console.print(
        f"[bold]Upscale:[/bold] {s.get('upscale_mode', 'auto')} · "
        f"[bold]Aspect:[/bold] {s.get('aspect_mode', 'original')}"
    )
    console.print("режимы: vsearch player upscale auto|off|anime|film · aspect original|crop|stretch")


def cmd_player_upscale(mode):
    allowed = ("auto", "off", "anime", "film")
    if mode not in allowed:
        console.print(f"[red]режимы: {', '.join(allowed)}[/red]")
        return
    s = config.load_settings()
    s["upscale_mode"] = mode
    config.save_settings(s)
    console.print(f"[green]upscale: {mode}[/green]")


def cmd_player_aspect(mode):
    allowed = ("original", "crop", "stretch")
    if mode not in allowed:
        console.print(f"[red]режимы: {', '.join(allowed)}[/red]")
        return
    s = config.load_settings()
    s["aspect_mode"] = mode
    config.save_settings(s)
    console.print(f"[green]aspect: {mode}[/green]")


def cmd_refresh():
    config.reset_cache()
    console.print("[green]кэш очищен[/green]")


def cmd_backup():
    from . import backup

    out = backup.create()
    if out:
        console.print(f"[green]бэкап: {out}[/green]")
    else:
        console.print("[red]бэкап не создался[/red]")


def cmd_restore():
    from . import backup

    out = backup.restore()
    if out:
        console.print(f"[green]восстановлено из: {out}[/green]")
    else:
        console.print("[red]бэкапов нет[/red]")


def menu():
    while True:
        header_rows = banner(console)
        if console.height >= 20 and console.width >= 32:
            console.print("[dim]  Фильмы и сериалы  ·  Rutube[/dim]")
            header_rows += 1
        item, action = select(
            MENU_ITEMS,
            header_rows=header_rows,
            title="Главное меню",
            keys={"h": "история"} if sys.stdin.isatty() else None,
            line=lambda m: m[1],
            enter_help="выбрать",
        )
        if item is None:
            console.print("[dim]пока![/dim]")
            break
        if action == "h":
            cmd_watchlist_history()
            continue
        cmd = item[0]
        if cmd == "exit":
            console.print("[dim]пока![/dim]")
            break
        if cmd == "search":
            query = _prompt("Что ищем? ")
            if query:
                cmd_search(query)
        elif cmd == "new":
            cmd_new()
        elif cmd == "marathon":
            cmd_marathon()
        elif cmd == "watchlist":
            cmd_watchlist_list()
        elif cmd == "series":
            cmd_series_list()
        elif cmd == "queue":
            cmd_marathon_queue()


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="vsearch", description="Поиск и просмотр фильмов на Rutube из терминала"
    )
    sub = parser.add_subparsers(dest="cmd")

    p = sub.add_parser("search", help="поиск фильмов")
    p.add_argument("query", nargs="+")

    p = sub.add_parser("new", help="свежие фильмы")
    tmdb_sources = ["now", "now_playing", "popular", "upcoming", "top", "top_rated"]
    p.add_argument(
        "source",
        nargs="?",
        choices=tmdb_sources
        + ["rutube"]
        + list(TAG_FEEDS)
        + list(GENRE_TAGS),
        help="источник: TMDB-фиды, курируемые теги Rutube (new/2026/2025/2024) или жанр",
    )

    p = sub.add_parser("marathon", help="марафоны по франшизам")
    p.add_argument("name", nargs="?")
    p.add_argument("--watch", action="store_true", help="проиграть всё подряд")
    sub.add_parser("marathon-queue", help="очередь марафонов")
    sub.add_parser("marathon-next", help="следующая часть из очереди")
    p = sub.add_parser("marathon-add", help="добавить марафон в очередь")
    p.add_argument("name", nargs="+")

    p = sub.add_parser("watch", help="проиграть url или искать фильм")
    p.add_argument("target")

    p = sub.add_parser("list", help="список фильмов")
    sub2 = p.add_subparsers(dest="list_cmd")
    sub2.add_parser("list", help="показать список")
    sub2.add_parser("next", help="смотреть следующий")
    p2 = sub2.add_parser("add", help="добавить фильмы через /")
    p2.add_argument("raw", nargs="+")
    p2 = sub2.add_parser("done", help="отметить просмотренным")
    p2.add_argument("num", type=int)
    p2 = sub2.add_parser("rate", help="оценить из истории")
    p2.add_argument("num", type=int)
    p2.add_argument("rating", type=int)
    sub2.add_parser("history", help="история просмотров")
    sub2.add_parser("stats", help="статистика")

    p = sub.add_parser("series", help="сериалы")
    sub3 = p.add_subparsers(dest="series_cmd")
    sub3.add_parser("list", help="показать сериалы")
    sub3.add_parser("next", help="следующая серия")
    p2 = sub3.add_parser("add", help="добавить сериал")
    p2.add_argument("title", nargs="+")
    p2.add_argument("-s", "--season", type=int, default=1)
    p2.add_argument("-e", "--episode", type=int, default=1)
    p2 = sub3.add_parser("set", help="поставить сезон/серию")
    p2.add_argument("title", nargs="+")
    p2.add_argument("-s", "--season", type=int, default=1)
    p2.add_argument("-e", "--episode", type=int, default=1)
    p2 = sub3.add_parser("done", help="отметить серию просмотренной")
    p2.add_argument("title", nargs="+")
    p2 = sub3.add_parser("del", help="удалить сериал")
    p2.add_argument("title", nargs="+")

    p = sub.add_parser("player", help="режимы проигрывателя")
    sub4 = p.add_subparsers(dest="player_cmd")
    p2 = sub4.add_parser("upscale", help="auto|off|anime|film")
    p2.add_argument("mode")
    p2 = sub4.add_parser("aspect", help="original|crop|stretch")
    p2.add_argument("mode")
    sub4.add_parser("status", help="текущие режимы")

    sub.add_parser("refresh", help="очистить кэш")
    sub.add_parser("backup", help="создать бэкап данных")
    sub.add_parser("restore", help="восстановить из последнего бэкапа")

    args = parser.parse_args(argv)

    try:
        if args.cmd is None:
            menu()
        elif args.cmd == "search":
            return cmd_search(" ".join(args.query))
        elif args.cmd == "new":
            cmd_new(getattr(args, "source", None))
        elif args.cmd == "marathon":
            cmd_marathon(args.name, args.watch)
        elif args.cmd == "marathon-queue":
            cmd_marathon_queue()
        elif args.cmd == "marathon-next":
            cmd_marathon_next()
        elif args.cmd == "marathon-add":
            cmd_marathon_add(" ".join(args.name))
        elif args.cmd == "watch":
            cmd_watch(args.target)
        elif args.cmd == "list":
            lc = args.list_cmd or "list"
            if lc == "next":
                cmd_watchlist_next()
            elif lc == "add":
                cmd_watchlist_add(" ".join(args.raw))
            elif lc == "done":
                cmd_watchlist_done(args.num)
            elif lc == "rate":
                cmd_watchlist_rate(args.num, args.rating)
            elif lc == "history":
                cmd_watchlist_history()
            elif lc == "stats":
                cmd_watchlist_stats()
            else:
                cmd_watchlist_list()
        elif args.cmd == "series":
            sc = args.series_cmd or "list"
            if sc == "next":
                cmd_series_next()
            elif sc == "add":
                cmd_series_add(" ".join(args.title), args.season, args.episode)
            elif sc == "set":
                cmd_series_set(" ".join(args.title), args.season, args.episode)
            elif sc == "done":
                cmd_series_done(" ".join(args.title))
            elif sc == "del":
                cmd_series_del(" ".join(args.title))
            else:
                cmd_series_list()
        elif args.cmd == "player":
            pc = args.player_cmd or "status"
            if pc == "upscale":
                cmd_player_upscale(args.mode)
            elif pc == "aspect":
                cmd_player_aspect(args.mode)
            else:
                cmd_player_status()
        elif args.cmd == "refresh":
            cmd_refresh()
        elif args.cmd == "backup":
            cmd_backup()
        elif args.cmd == "restore":
            cmd_restore()
    except KeyboardInterrupt:
        console.print("\n[dim]пока![/dim]")
    except RutubeError as exc:
        console.print(f"[red]{exc}[/red]")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
