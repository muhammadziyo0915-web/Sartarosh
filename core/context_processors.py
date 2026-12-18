from django.conf import settings
from core.bot_manager import is_bot_running
from core.server_manager import is_server_running


def telegram_settings(request):
    user = getattr(request, "user", None)
    is_director = bool(
        user is not None
        and user.is_authenticated
        and (user.is_staff or user.is_superuser or getattr(getattr(user, "profile", None), "role", "") == "director")
    )

    return {
        "TELEGRAM_BOT_LINK": getattr(settings, "TELEGRAM_BOT_LINK", ""),
        "BOT_IS_RUNNING": is_bot_running(),
        "BOT_STATUS_TEXT": "ON" if is_bot_running() else "OFF",
        "SERVER_IS_RUNNING": is_server_running(),
        "IS_DIRECTOR": is_director,
    }
