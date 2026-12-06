
#!/usr/bin/env python
"""Точка входу для виконання адміністративних команд Django."""

import os
import sys


def main() -> None:
    """Ініціалізує налаштування та виконує команду Django."""
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

    try:
        from django.core.management import execute_from_command_line
    except ImportError as error:
        raise ImportError(
            'Could not import Django. Make sure Django is installed '
            'and the virtual environment is activated.'
        ) from error

    execute_from_command_line(sys.argv)


if __name__ == '__main__':
    main()
