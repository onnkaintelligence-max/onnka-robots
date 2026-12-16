"""Settings, read from environment variables (GitHub Actions secrets in production)."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    supabase_url: str = os.getenv("SUPABASE_URL", os.getenv("NEXT_PUBLIC_SUPABASE_URL", ""))
    supabase_key: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    anthropic_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    model_fast: str = os.getenv("ONNKA_MODEL_FAST", "claude-haiku-5-5")      # summaries, translations, classification
    model_writer: str = os.getenv("ONNKA_MODEL_WRITER", "claude-sonnet-5-5")  # news articles
    # Free alternatives (no credit card): Google AI Studio (Gemini) and GroqCloud. Used when no Claude key,
    # or as fallback when a provider is rate-limited. Model names are picked automatically if left empty.
    gemini_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "")
    groq_key: str = os.getenv("GROQ_API_KEY", "")
    groq_model: str = os.getenv("GROQ_MODEL", "")
    site_url: str = os.getenv("SITE_URL", "https://onnka.africa").rstrip("/")
    gdelt_proxy: str = os.getenv("GDELT_PROXY", "https://onnka-site.vercel.app/api/gdelt")  # the site relays GDELT searches
    revalidate_secret: str = os.getenv("REVALIDATE_SECRET", "")
    resend_key: str = os.getenv("RESEND_API_KEY", "")
    email_from: str = os.getenv("EMAIL_FROM", "Onnka <alertes@onnka.africa>")
    telegram_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_channel: str = os.getenv("TELEGRAM_CHANNEL", "")  # e.g. @onnka_africa
    reliefweb_appname: str = os.getenv("RELIEFWEB_APPNAME", "")
    careerjet_key: str = os.getenv("CAREERJET_API_KEY", "")   # free publisher key: careerjet.com/partners
    jooble_keys: str = os.getenv("JOOBLE_KEYS", "")           # one free key per country site, e.g. "ng:KEY1,gh:KEY2"
    talent_publisher: str = os.getenv("TALENT_PUBLISHER_ID", "")  # Talent.com publisher programme (job API)
    youtube_key: str = os.getenv("YOUTUBE_API_KEY", "")
    pexels_key: str = os.getenv("PEXELS_API_KEY", "")
    kaggle_user: str = os.getenv("KAGGLE_USERNAME", "")
    kaggle_key: str = os.getenv("KAGGLE_KEY", "")
    dry_run: bool = os.getenv("ONNKA_DRY_RUN", "") == "1"

    @property
    def db_ready(self) -> bool:
        return bool(self.supabase_url and self.supabase_key)

    @property
    def ai_ready(self) -> bool:
        return bool(self.anthropic_key or self.gemini_key or self.groq_key)


settings = Settings()

LOCALES = ("fr", "en", "ar", "pt", "es", "sw")
LANG_NAMES = {"fr": "French", "en": "English", "ar": "Arabic (Modern Standard)", "pt": "Portuguese", "es": "Spanish", "sw": "Swahili (Kiswahili)"}
