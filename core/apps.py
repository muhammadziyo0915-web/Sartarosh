import os
import sys

from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        # Botni faqat runserver ishga tushganda yoki launcher orqali ishga tushganda yoqamiz.
        # Migrate, shell, check kabi buyruqlarni botga sababchi qilmaymiz.
        if not any(arg == "runserver" for arg in sys.argv):
            return

        run_main = os.environ.get("RUN_MAIN") == "true"
        no_reloader = "--noreload" in sys.argv
        if not (run_main or no_reloader):
            return

        from django.conf import settings

        if os.getenv("TELEGRAM_BOT_AUTOSTART", "1") != "1":
            return
        token = getattr(settings, "TELEGRAM_BOT_TOKEN", "")
        if not token or token.startswith(("PASTE_", "YOUR_")):
            return

        from core.bot_manager import is_bot_running, start_bot

        if not is_bot_running():
            start_bot()
