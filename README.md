# TorrServer → Jellyfin Sync

Лёгкий сервис на чистом Python (только стандартная библиотека, без зависимостей), который синхронизирует торренты из **TorrServer** в библиотеку **Jellyfin** через `.strm`-файлы.

## Что делает

- Раз в `POLL_INTERVAL` секунд опрашивает API TorrServer.
- Раскладывает видеофайлы в `torrserver_strm/movies/` и `torrserver_strm/shows/`.
- Автоматически формирует названия папок с годом и `[tmdbid-…]` (если метаданные есть в TorrServer, например из Lampa/NUM) и раскладывает одиночные сезоны по `Season XX`.
- Автоматически убирает дубли, если вы перебирали несколько раздач одного фильма или сезона (оставляет самую свежую и по умолчанию удаляет старую раздачу в TorrServer; управляется через `DEDUP_MODE`).
- Удаляет `.strm` и пустые папки, когда торрент удалён из TorrServer.
- При изменениях запускает обновление библиотеки в Jellyfin (`/Library/Refresh`).

## Быстрый старт

1. Клонируйте репозиторий и создайте файл `.env`:

   ```bash
   git clone https://github.com/m34t-bicyc13/torrserver-jellyfin-sync.git
   cd torrserver-jellyfin-sync
   cp .env.example .env
   ```

2. Отредактируйте `.env`:
   - В `TORRSERVER_PUBLIC_URL` укажите адрес вашего TorrServer в локальной сети (например `http://192.168.1.100:8090`), чтобы ссылки внутри `.strm` открывались с телевизора/клиентов.
   - В `JELLYFIN_API_KEY` вставьте ключ из Jellyfin (**Панель управления → Дополнительно → API-ключи**).

3. Запустите контейнер:

   ```bash
   docker compose up -d
   ```

## Подключение в Jellyfin

1. Примонтируйте папку `torrserver_strm` в контейнер Jellyfin (read-only):

   ```yaml
   services:
     jellyfin:
       volumes:
         - /путь/к/torrserver-jellyfin-sync/torrserver_strm:/torrserver:ro
   ```

   *(Если `jellyfin` и `torrserver-sync` живут в одном `compose.yaml`, можно просто добавить секцию `torrserver-sync` в ваш существующий `compose.yaml` и примонтировать `./torrserver_strm:/torrserver:ro`.)*

2. В веб-интерфейсе Jellyfin (**Панель управления → Библиотеки → Добавить медиатеку**) добавьте:
   - **Фильмы** → `/torrserver/movies`
   - **Сериалы** → `/torrserver/shows`

## Переменные окружения

| Переменная | По умолчанию | Описание |
|---|---|---|
| `TORRSERVER_API_URL` | `http://127.0.0.1:8090` | URL TorrServer, к которому обращается скрипт |
| `TORRSERVER_PUBLIC_URL` | значение `TORRSERVER_API_URL` | URL TorrServer, записываемый внутрь `.strm`-файлов |
| `JELLYFIN_URL` | `http://127.0.0.1:8096` | URL сервера Jellyfin |
| `JELLYFIN_API_KEY` | *(пусто)* | API-ключ Jellyfin для `/Library/Refresh` (опционально) |
| `OUT_DIR` | `/torrserver` | Каталог, куда сохраняются `movies/` и `shows/` |
| `POLL_INTERVAL` | `15` | Интервал опроса TorrServer (сек.) |
| `DEDUP_MODE` | `torrserver` | Дедупликация повторных раздач: `torrserver` (удаляет старые дубли и в TorrServer, и в `.strm`), `strm` (только в Jellyfin), `off` (выкл.) |

## Полезное

- **Разовый запуск без цикла** (например, для проверки или `cron`):

  ```bash
  python torrserver_sync.py --once
  ```

- **Сеть Docker:** `compose.yaml` использует `network_mode: host`, что удобно, когда TorrServer и Jellyfin работают на том же Linux-хосте/NAS. Если ваши контейнеры общаются по общей Docker-сети, уберите `network_mode: host`, добавьте `networks:` и укажите адреса вида `http://torrserver:8090` и `http://jellyfin:8096`.
- **Права на NAS (Synology и др.):** при необходимости раскомментируйте `user: "UID:GID"` в `compose.yaml` под пользователя, от которого работает Jellyfin.
