# SSH MCP Server

Локальный MCP-сервер для SSH-диагностики тестовых стендов. MCP-клиент
запускает его через `stdio`. Оператор задаёт профили стендов и разрешённые вызовы.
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

## Настройка стенда

Скопируйте [config.example.toml](config.example.toml), укажите свой адрес, имя
SSH-пользователя, службу и разрешённые пути. Подготовьте `known_hosts` с
публичным ключом стенда, сверив его отпечаток через доверенный канал. Для
порта, отличного от 22, используйте формат `[хост]:порт`.

Для файлового источника создайте указанный в профиле файл с правами `0600`
от имени пользователя, запускающего MCP. Введите пароль в файл одной строкой.
Пробелы сохраняются. Для Secret Service сохраните пароль через
`keyring --keyring-backend keyring.backends.SecretService.Keyring set ssh-mcp qa`
и замените блок пароля в TOML.

```toml
[servers.qa.password]
source = "secret_service"
service = "ssh-mcp"
account = "qa"
```

В MCP-клиенте зарегистрируйте сервер с транспортом `stdio`. Укажите
абсолютный путь к установленному `ssh-mcp-server` и аргументы
`["--config", "/absolute/path/config.toml"]`.

Вызовите `describe_access` без аргументов, затем с `{"server": "qa"}`.
В примере `run_command` принимает точную строку
`systemctl is-active example.service`, а `run_operation` принимает
`operation = "service_logs"` и объект `args` со службой и числом строк.
`download` сохраняет файл из разрешённой области на стенде. С `local_path`
он создаёт новый файл по указанному абсолютному пути. При пропуске
`local_path` файл сохраняется в приватном каталоге внутри `/tmp`.

Для правки правил запишите новый TOML в отдельный файл в том же каталоге
и замените конфигурацию одним переименованием. Следующий вызов прочитает
обновлённые правила. Оператор отвечает за эффекты разрешённых команд
и за защиту компонентов удалённых путей от подмены во время скачивания.

## Приёмка на локальном Linux-стенде

Для запуска нужен Docker с cgroup v2. Временный контейнер запускает systemd
в приватном пространстве cgroup с флагом `--privileged`, без томов хоста.
SSH публикуется только на `127.0.0.1`.

```sh
docker build -t ssh-mcp-systemd-mvp:local tests/systemd-stand
uv run --locked python tests/systemd-stand/acceptance.py
```

Сценарий запускает стенд, подготавливает профиль с одноразовым паролем и
проходит диагностику, скачивание, выдачу и отзыв разрешения в одном MCP-сеансе.
По завершении он выводит замеры и останавливает временный контейнер.
