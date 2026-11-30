# SSH MCP Server

Локальный MCP-сервер для SSH-диагностики тестовых стендов. MCP-клиент
запускает его через `stdio`. Оператор задаёт профили стендов и разрешённые вызовы.
Проект на этапе каркаса. Сейчас доступна справка CLI и проверка аргумента `--config`.
Архитектура и контракт MVP описаны в [ADR 0001](docs/adr/0001-local-ssh-mcp.md).

## Установка

Для разработки нужны Linux и Python 3.11 или новее. Выполняйте команды из корня репозитория.

### Через uv

```sh
uv sync --locked
uv run --locked ssh-mcp-server --help
```

`uv sync` создаёт `.venv` и устанавливает проект, рабочие зависимости и группу
`dev` по версиям из `uv.lock`. Для установки проекта только с рабочими
зависимостями используйте `uv sync --locked --no-dev`.

### Через pip

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install --group dev -e .
```

`-e .` устанавливает проект из текущего каталога в редактируемом режиме.
Рабочие зависимости pip берёт из `[project].dependencies` в `pyproject.toml`.
Флаг `--group dev` добавляет зависимости для разработки и требует pip 25.1
или новее. При установке через pip версии разрешаются по `pyproject.toml`.

## Проверки

```sh
uv run --locked python -m pytest -q
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv run --locked mypy --strict src tests
```

В активированном окружении после установки через pip запускайте те же команды
без префикса `uv run --locked`.
