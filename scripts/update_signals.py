#!/usr/bin/env python3
"""Atualiza sinais do radar a partir de feeds RSS/Atom públicos.

Somente biblioteca padrão do Python. O script preserva os sinais existentes,
deduplica por URL/título normalizados e adiciona apenas itens novos dentro do
limite configurado. Itens automáticos são marcados para revisão: título e
resumo vêm do feed; nenhuma compra, valor ou data é inventado.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config" / "sources.json"
DEFAULT_DATA = ROOT / "data" / "signals.json"
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "gclid", "fbclid", "mc_cid", "mc_eid", "ref", "source",
}
CONFIDENCE_LABELS = {"baixa": "Baixa", "media": "Média", "média": "Média"}
RELEVANCE_ORDER = {"alta": 3, "media": 2, "baixa": 1}


def normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_html(value: Any, max_chars: int | None = None) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"<script\b[^>]*>.*?</script>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if max_chars and len(text) > max_chars:
        text = text[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return text


def slugify(value: str, max_chars: int = 56) -> str:
    slug = normalize_text(value).replace(" ", "-").strip("-")
    return (slug[:max_chars].rstrip("-") or "sinal-automatico")


def canonical_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    query = [
        (key, val)
        for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS
    ]
    path = re.sub(r"/+$", "", parsed.path) or "/"
    return urllib.parse.urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            urllib.parse.urlencode(query),
            "",
        )
    )


def title_tokens(value: Any) -> set[str]:
    title = re.split(r"\s+[-–—]\s+", str(value or ""), maxsplit=1)[0]
    stopwords = {
        "a", "ao", "aos", "as", "com", "da", "das", "de", "do", "dos", "e",
        "em", "na", "nas", "no", "nos", "o", "os", "para", "por", "que",
        "se", "um", "uma",
    }
    return {
        token
        for token in normalize_text(title).split()
        if len(token) > 2 and token not in stopwords
    }


def titles_are_similar(left: set[str], right: set[str]) -> bool:
    if not left or not right:
        return False
    intersection = len(left & right)
    union = len(left | right)
    containment = intersection / min(len(left), len(right))
    return intersection / union >= 0.5 or containment >= 0.75


def parse_feed_date(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
        if parsed is not None:
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    iso = raw.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def child_text(element: ET.Element, names: set[str]) -> str:
    for child in list(element):
        if local_name(child.tag) in names:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def entry_link(element: ET.Element) -> str:
    # RSS: <link>URL</link>. Atom: <link href="URL" rel="alternate"/>.
    fallback = ""
    for child in list(element):
        if local_name(child.tag) != "link":
            continue
        href = (child.attrib.get("href") or "").strip()
        text = "".join(child.itertext()).strip()
        rel = (child.attrib.get("rel") or "alternate").lower()
        candidate = href or text
        if candidate and rel in {"alternate", ""}:
            return candidate
        if candidate and not fallback:
            fallback = candidate
    return fallback


def parse_feed(xml_bytes: bytes, source: dict[str, Any]) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_bytes)
    entries: list[dict[str, Any]] = []
    for element in root.iter():
        if local_name(element.tag) not in {"item", "entry"}:
            continue
        title = clean_html(child_text(element, {"title"}))
        url = canonical_url(entry_link(element))
        if not title or not url:
            continue
        summary = clean_html(
            child_text(element, {"description", "summary", "content", "encoded"})
        )
        # Google News costuma repetir "Título - Fonte" na descrição.
        if normalize_text(summary).startswith(normalize_text(title)):
            summary = ""
        date_raw = child_text(
            element, {"pubdate", "published", "updated", "date", "dc:date"}
        )
        entries.append(
            {
                "title": title,
                "url": url,
                "summary": summary,
                "publishedAt": parse_feed_date(date_raw),
                "source": source,
            }
        )
    return entries


def fetch_feed(source: dict[str, Any], timeout: float, user_agent: str) -> list[dict[str, Any]]:
    url = str(source.get("url") or "").strip()
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError(f"URL de fonte inválida: {url!r}")
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.5",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read()
        if response.headers.get("Content-Encoding", "").lower() == "gzip":
            payload = gzip.decompress(payload)
    return parse_feed(payload, source)


def term_matches(normalized_haystack: str, terms: list[Any]) -> list[str]:
    matches: list[str] = []
    padded = f" {normalized_haystack} "
    for term in terms or []:
        normalized_term = normalize_text(term)
        if normalized_term and f" {normalized_term} " in padded:
            matches.append(str(term))
    return matches


def first_rule_match(
    normalized_haystack: str,
    rules: dict[str, Any],
    default: str,
) -> str:
    best_label = default
    best_count = 0
    for label, terms in (rules or {}).items():
        count = len(term_matches(normalized_haystack, terms if isinstance(terms, list) else []))
        if count > best_count:
            best_label = str(label)
            best_count = count
    return best_label


def matched_labels(normalized_haystack: str, rules: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for label, terms in (rules or {}).items():
        if term_matches(normalized_haystack, terms if isinstance(terms, list) else []):
            labels.append(str(label))
    return labels


def classify(entry: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    source = entry["source"]
    haystack = normalize_text(f"{entry['title']} {entry.get('summary', '')}")
    if term_matches(haystack, config.get("excludeTerms", [])):
        return None
    required = term_matches(haystack, config.get("requiredAnyTerms", []))
    if not required:
        return None

    source_terms = term_matches(haystack, source.get("terms", []))
    category = first_rule_match(
        haystack,
        config.get("categoryRules", {}),
        str(source.get("defaultCategory") or "Mercado"),
    )
    relevance = "baixa"
    for candidate in ("alta", "media", "baixa"):
        terms = (config.get("relevanceRules", {}) or {}).get(candidate, [])
        if term_matches(haystack, terms):
            relevance = candidate
            break

    alert = bool(term_matches(haystack, config.get("alertTerms", [])))
    company = str(source.get("companyHint") or "").strip()
    detected_company = first_rule_match(haystack, config.get("companyRules", {}), "")
    if detected_company:
        company = detected_company
    if not company:
        company = "Empresa não identificada"

    location = first_rule_match(haystack, config.get("locationRules", {}), "Não informado")
    products = matched_labels(haystack, config.get("productRules", {}))
    if not products:
        products = ["Equipamentos para correias transportadoras"]

    # Pontuação transparente, com tetos para termos genéricos repetidos e
    # penalidade para ruído financeiro/operacional. Não é uma probabilidade.
    negative = term_matches(haystack, config.get("negativeTerms", []))
    strong = term_matches(haystack, config.get("strongTerms", []))
    score = min(len(required) * 2, 6) + min(len(source_terms), 4)
    score += RELEVANCE_ORDER.get(relevance, 1)
    score += 2 if alert else 0
    score += 2 if detected_company else 0
    score -= len(negative) * 4
    if not strong:
        score -= int((config.get("limits") or {}).get("missingStrongTermPenalty") or 4)

    confidence_key = normalize_text(source.get("confidence") or "baixa")
    if confidence_key not in CONFIDENCE_LABELS:
        confidence_key = "baixa"
    # Automação por RSS nunca passa de confiança média.
    confidence = CONFIDENCE_LABELS[confidence_key]

    published_at: datetime | None = entry.get("publishedAt")
    date_label = (
        published_at.astimezone(timezone.utc).strftime("%d/%m/%Y")
        if published_at
        else "Data não informada pela fonte"
    )
    max_summary = int((config.get("limits") or {}).get("maxSummaryChars") or 650)
    summary = clean_html(entry.get("summary") or entry["title"], max_summary)
    digest = hashlib.sha1(entry["url"].encode("utf-8")).hexdigest()[:8]

    signal = {
        "id": f"{slugify(entry['title'])}-{digest}",
        "category": category,
        "alert": alert,
        "relevance": relevance,
        "confidence": confidence,
        "state": "Fato publicado",
        "title": clean_html(entry["title"], 220),
        "company": company,
        "location": location,
        "date": date_label,
        "summary": summary,
        "why": (
            "Sinal automático coletado de fonte pública por regras de termos. "
            "Pode indicar movimento de mercado, projeto ou concorrente relacionado "
            "a correias transportadoras, mas não confirma compra, contratação ou "
            "oportunidade para a Feeltech. Revisar a fonte original antes de "
            "qualquer decisão comercial."
        ),
        "products": products,
        "sourceName": str(source.get("name") or "Fonte pública RSS/Atom"),
        "sourceUrl": entry["url"],
        "origin": "automatico_rss",
        "reviewRecommended": True,
        "detectedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "_score": score,
        "_publishedAt": published_at.isoformat() if published_at else "",
    }
    return signal


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def executive_summary(signals: list[dict[str, Any]]) -> list[dict[str, str]]:
    def rank(signal: dict[str, Any]) -> tuple[int, int, str]:
        return (
            RELEVANCE_ORDER.get(str(signal.get("relevance")), 1),
            1 if signal.get("alert") else 0,
            str(signal.get("detectedAt") or signal.get("date") or ""),
        )

    selected = sorted(signals, key=rank, reverse=True)[:3]
    items: list[dict[str, str]] = []
    for signal in selected:
        text = clean_html(signal.get("summary") or "", 240)
        first_sentence = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0]
        items.append(
            {
                "title": clean_html(signal.get("title") or "", 180),
                "text": first_sentence or text,
            }
        )
    return items


def prune_signals(
    signals: list[dict[str, Any]], max_total: int
) -> tuple[list[dict[str, Any]], int]:
    if max_total <= 0 or len(signals) <= max_total:
        return signals, 0
    excess = len(signals) - max_total
    # Nunca remove sinais manuais/verificados; remove automáticos do fim da
    # lista, onde ficam os mais antigos após novas inserções no início.
    removable_indexes = [
        index
        for index in range(len(signals) - 1, -1, -1)
        if signals[index].get("origin") == "automatico_rss"
    ][:excess]
    remove = set(removable_indexes)
    return [signal for i, signal in enumerate(signals) if i not in remove], len(remove)


def update_signals(
    config: dict[str, Any],
    data: dict[str, Any],
    *,
    offline: bool = False,
    max_new_override: int | None = None,
    verbose: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    limits = config.get("limits") or {}
    max_new = int(
        max_new_override
        if max_new_override is not None
        else limits.get("maxNewPerRun") or 8
    )
    max_total = int(limits.get("maxTotalSignals") or 80)
    timeout = float(limits.get("timeoutSeconds") or 20)
    lookback_days = int(limits.get("lookbackDays") or 60)
    min_score = int(limits.get("minScore") or 4)
    request_delay = max(0.0, float(limits.get("requestDelaySeconds") or 0))
    user_agent = str(config.get("userAgent") or "InteligenciaMercadoFeeltech/1.0")

    existing = data.get("signals")
    if not isinstance(existing, list):
        raise ValueError("data/signals.json precisa conter uma lista em 'signals'.")

    seen_urls = {
        canonical_url(signal.get("sourceUrl"))
        for signal in existing
        if isinstance(signal, dict) and canonical_url(signal.get("sourceUrl"))
    }
    seen_urls.update(
        canonical_url(signal.get("source2Url"))
        for signal in existing
        if isinstance(signal, dict) and canonical_url(signal.get("source2Url"))
    )
    seen_titles = {
        normalize_text(signal.get("title"))
        for signal in existing
        if isinstance(signal, dict) and normalize_text(signal.get("title"))
    }
    seen_title_tokens = [
        title_tokens(signal.get("title"))
        for signal in existing
        if isinstance(signal, dict) and title_tokens(signal.get("title"))
    ]

    stats: dict[str, Any] = {
        "sourcesEnabled": 0,
        "sourcesOk": 0,
        "sourcesFailed": 0,
        "entriesRead": 0,
        "candidates": 0,
        "duplicates": 0,
        "belowScore": 0,
        "tooOld": 0,
        "added": 0,
        "pruned": 0,
        "errors": [],
    }
    candidates: list[dict[str, Any]] = []
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days) if lookback_days > 0 else None

    if offline:
        stats["offline"] = True
    else:
        for source in config.get("sources", []):
            if not isinstance(source, dict) or not source.get("enabled", True):
                continue
            stats["sourcesEnabled"] += 1
            if stats["sourcesEnabled"] > 1 and request_delay:
                time.sleep(request_delay)
            source_name = str(source.get("name") or source.get("id") or "fonte sem nome")
            try:
                entries = fetch_feed(source, timeout, user_agent)
            except (
                OSError,
                ValueError,
                ET.ParseError,
                urllib.error.URLError,
                urllib.error.HTTPError,
            ) as exc:
                stats["sourcesFailed"] += 1
                stats["errors"].append(f"{source_name}: {exc}")
                if verbose:
                    print(f"[erro] {source_name}: {exc}", file=sys.stderr)
                continue

            stats["sourcesOk"] += 1
            stats["entriesRead"] += len(entries)
            for entry in entries:
                published_at = entry.get("publishedAt")
                if cutoff and published_at and published_at < cutoff:
                    stats["tooOld"] += 1
                    continue
                signal = classify(entry, config)
                if signal is None:
                    continue
                stats["candidates"] += 1
                if int(signal.get("_score") or 0) < min_score:
                    stats["belowScore"] += 1
                    continue
                url_key = canonical_url(signal.get("sourceUrl"))
                title_key = normalize_text(signal.get("title"))
                tokens = title_tokens(signal.get("title"))
                if (
                    url_key in seen_urls
                    or title_key in seen_titles
                    or any(titles_are_similar(tokens, seen) for seen in seen_title_tokens)
                ):
                    stats["duplicates"] += 1
                    continue
                seen_urls.add(url_key)
                seen_titles.add(title_key)
                seen_title_tokens.append(tokens)
                candidates.append(signal)
                if verbose:
                    print(
                        f"[candidato] score={signal['_score']} "
                        f"{signal['category']}/{signal['relevance']} — {signal['title']}"
                    )

    candidates.sort(
        key=lambda signal: (
            int(signal.get("_score") or 0),
            str(signal.get("_publishedAt") or ""),
        ),
        reverse=True,
    )
    selected = candidates[: max(0, max_new)]
    for signal in selected:
        signal.pop("_score", None)
        signal.pop("_publishedAt", None)

    updated = dict(data)
    combined = selected + existing
    combined, pruned = prune_signals(combined, max_total)
    stats["added"] = len(selected)
    stats["pruned"] = pruned

    if selected or pruned:
        updated["signals"] = combined
        updated["updatedAt"] = datetime.now(timezone.utc).date().isoformat()
        updated["generatedBy"] = "curadoria manual + automação RSS por regras"
        updated["executiveSummary"] = executive_summary(combined)
    return updated, stats


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Atualiza data/signals.json a partir de fontes RSS/Atom públicas."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Busca e classifica, mas não grava o JSON.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Não acessa a rede; valida configuração/dados e não adiciona sinais.",
    )
    parser.add_argument(
        "--max-new",
        type=int,
        default=None,
        help="Sobrescreve limits.maxNewPerRun nesta execução.",
    )
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_json(args.config)
        data = load_json(args.data)
        if not isinstance(config, dict) or not isinstance(data, dict):
            raise ValueError("Configuração e dados precisam ser objetos JSON.")
        updated, stats = update_signals(
            config,
            data,
            offline=args.offline,
            max_new_override=args.max_new,
            verbose=args.verbose,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    changed = updated != data
    if changed and not args.dry_run and not args.offline:
        atomic_write_json(args.data, updated)

    mode = "offline" if args.offline else "dry-run" if args.dry_run else "atualização"
    print(
        f"Modo: {mode}; fontes OK/falhas: {stats['sourcesOk']}/{stats['sourcesFailed']}; "
        f"itens lidos: {stats['entriesRead']}; candidatos: {stats['candidates']}; "
        f"duplicados: {stats['duplicates']}; abaixo do score: {stats['belowScore']}; "
        f"antigos: {stats['tooOld']}; novos: {stats['added']}; removidos: {stats['pruned']}."
    )
    if stats["errors"]:
        print("Fontes com falha (as demais continuaram):", file=sys.stderr)
        for error in stats["errors"]:
            print(f"- {error}", file=sys.stderr)
    if args.dry_run or args.offline:
        print("Nenhum arquivo foi gravado.")
    elif changed:
        print(f"Arquivo atualizado atomicamente: {args.data}")
    else:
        print("Sem mudanças; arquivo preservado.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
