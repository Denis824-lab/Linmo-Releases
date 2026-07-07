"""Технические режимы перевода — наборы терминов для доменов."""

from __future__ import annotations

DOMAINS: dict[str, dict[str, str]] = {
    "IT": {
        "server": "сервер",
        "client": "клиент",
        "database": "база данных",
        "API": "API",
        "deployment": "развёртывание",
        "repository": "репозиторий",
        "commit": "коммит",
        "branch": "ветка",
        "merge": "слияние",
        "debugging": "отладка",
        "refactoring": "рефакторинг",
        "scalability": "масштабируемость",
        "latency": "задержка",
        "throughput": "пропускная способность",
        "cache": "кэш",
        "middleware": "промежуточное ПО",
        "microservice": "микросервис",
        "container": "контейнер",
        "orchestration": "оркестрация",
        "CI/CD": "CI/CD",
        "load balancing": "балансировка нагрузки",
        "authentication": "аутентификация",
        "authorization": "авторизация",
        "encryption": "шифрование",
        "firewall": "файрвол",
        "bandwidth": "пропускная способность",
        "frontend": "фронтенд",
        "backend": "бэкенд",
        "stack": "стек",
        "framework": "фреймворк",
        "runtime": "среда выполнения",
    },
    "Медицина": {
        "diagnosis": "диагноз",
        "symptom": "симптом",
        "treatment": "лечение",
        "prognosis": "прогноз",
        "anamnesis": "анамнез",
        "clinical": "клинический",
        "pathology": "патология",
        "etiology": "этиология",
        "pharmacology": "фармакология",
        "dosage": "дозировка",
        "contraindication": "противопоказание",
        "side effect": "побочный эффект",
        "surgery": "хирургия",
        "anesthesia": "анестезия",
        "biopsy": "биопсия",
        "chronic": "хронический",
        "acute": "острый",
        "outpatient": "амбулаторный",
        "inpatient": "стационарный",
    },
    "Юриспруденция": {
        "plaintiff": "истец",
        "defendant": "ответчик",
        "court": "суд",
        "verdict": "вердикт",
        "jurisdiction": "юрисдикция",
        "statute": "статут",
        "regulation": "регулирование",
        "litigation": "судебный процесс",
        "arbitration": "арбитраж",
        "mediation": "медиация",
        "settlement": "соглашение",
        "liability": "ответственность",
        "negligence": "небрежность",
        "breach": "нарушение",
        "compliance": "соответствие",
        "intellectual property": "интеллектуальная собственность",
        "contract": "договор",
        "warranty": "гарантия",
    },
    "Инженерия": {
        "torque": "крутящий момент",
        "tensile": "на разрыв",
        "fatigue": "усталость",
        "stress": "напряжение",
        "strain": "деформация",
        "yield": "предел текучести",
        "modulus": "модуль",
        "tolerance": "допуск",
        "calibration": "калибровка",
        "prototype": "прототип",
        "specification": "спецификация",
        "schematic": "схема",
        "dimension": "размер",
        "load": "нагрузка",
        "bearing": "подшипник",
        "hydraulic": "гидравлический",
        "pneumatic": "пневматический",
        "thermal": "тепловой",
        "insulation": "изоляция",
    },
    "Бизнес": {
        "revenue": "выручка",
        "profit": "прибыль",
        "loss": "убыток",
        "ROI": "рентабельность инвестиций",
        "KPI": "ключевой показатель эффективности",
        "stakeholder": "заинтересованная сторона",
        "quarterly": "квартальный",
        "fiscal": "финансовый",
        "valuation": "оценка",
        "acquisition": "приобретение",
        "merger": "слияние",
        "diversification": "диверсификация",
        "market share": "доля рынка",
        "supply chain": "цепочка поставок",
        "logistics": "логистика",
        "benchmark": "эталон",
        "scalability": "масштабируемость",
        "monetization": "монетизация",
        "churn": "отток клиентов",
        "retention": "удержание",
    },
}

DOMAIN_LABELS = {
    "IT": "IT",
    "Медицина": "Медицина",
    "Юриспруденция": "Юриспруденция",
    "Инженерия": "Инженерия",
    "Бизнес": "Бизнес",
}

DOMAIN_NAMES = list(DOMAIN_LABELS.keys())


def apply_domain_glossary(text: str, domain: str) -> str:
    """Заменить термины домена в тексте (регистр-зависимо)."""
    from lingo.core.logging import get_logger
    logger = get_logger("core.domains")

    terms = DOMAINS.get(domain, {})
    if not terms:
        return text

    logger.debug("Применение глоссария домена: %s (%d терминов)", domain, len(terms))
    for en_term, ru_term in terms.items():
        text = text.replace(en_term, ru_term)
    return text
