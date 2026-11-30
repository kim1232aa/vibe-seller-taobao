"""Single source of truth for the ``captcha_auto_solve`` runtime toggle."""

import os

CAPTCHA_AUTO_SOLVE_ENV = 'CAPTCHA_AUTO_SOLVE'


def is_captcha_auto_solve_enabled() -> bool:
    """Whether automatic slider solving is enabled (default False / manual)."""
    return (
        os.environ.get(CAPTCHA_AUTO_SOLVE_ENV, 'false').strip().lower()
        == 'true'
    )


def set_captcha_auto_solve_env(enabled: bool) -> str:
    """Project ``captcha_auto_solve`` onto the process environment."""
    value = 'true' if enabled else 'false'
    os.environ[CAPTCHA_AUTO_SOLVE_ENV] = value
    return value
