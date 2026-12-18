# SchoolCheck – pokyny pre Claude

## Projekt

- Aplikácia beží v Dockeri za Traefikom. Tablet ju otvorí v Chrome.
- Claude cez MCP vytvára úlohy pre žiakov, číta odpovede a úlohy kontroluje. Pozri `HANDOFF.md` pre históriu a rozhodnutia.
- Text úlohy píš po slovensky, s diakritikou a jednoducho.

## Štruktúra

- `app/server.py` – jeden proces: MCP (`/mcp`), API pre tablet (`/api/device/...`), admin API (`/api/admin/...`), stránky.
- `app/store.py` – SQLite: žiaci, tablety, obrázky, úlohy, pokusy, kontroly.
- `app/markup.py` – parser formátu úlohy a hodnotenie. `FORMAT_HELP` je zdroj pravdy pre formát.
- `app/images.py` – načítanie obrázka zo SVG, data URL, base64 alebo URL.
- `app/static/index.html` – aplikácia pre tablet; `admin.html` – admin; `common.js`, `common.css` – spoločný kód.
- `tests/smoke_test.py` – test celého toku proti bežiacemu serveru.
- `examples/` – hotové texty úloh.

## Príkazy

- Lokálne spustenie: `cd app && DATA_DIR=./data MCP_TOKEN=test PORT=8080 DEV_ADMIN_USER=dev python server.py`
- Test: server bez `DEV_ADMIN_USER` a s prázdnou databázou, potom `SCHOOLCHECK_URL=http://127.0.0.1:8080 SCHOOLCHECK_MCP_TOKEN=test python tests/smoke_test.py`
- Docker: `docker compose up -d --build` (premenné v `.env`, pozri `README.md`)

## Pravidlá

- Kľúč odpovedí neposielaj do tabletu pred schválením úlohy. `/api/device/tests/{id}` posiela `key` iba pri stave `approved` a `show_results`.
- Admin overuje hlavička `Remote-User` od Authelia. Kontajner nepublikuje port. `DEV_ADMIN_USER` je iba pre vývoj.
- `mcp` je pripnuté na `>=1.30,<2`. Verzia 2 premenovala `FastMCP` na `MCPServer`. Prechod na v2 je samostatná úloha.
- ID políčok sú poradové (`p1`, `p2`, …). Obrázok políčko nie je. Zmena poradia značiek v texte mení ID.
- Odpoveď písaná prstom a odpoveď z veľkej plochy majú stav `manual`. Server ich neopraví sám.
- Pred `create_test` skontroluj správnosť každej odpovede v kľúči. Pri vybraných slovách skontroluj aj dĺžne (ý/í).
- Pri `returned` sa políčka so stavom `correct` zamknú: tablet ich ukáže zelené a žiak ich nezmení. Server pri ďalšom pokuse vezme starú odpoveď a dá stav `correct` (`grading.locked`). Netreba ich kontrolovať znova.
- Pred opakovacou úlohou zavolaj `get_mistakes` (štatistika chýb zo všetkých pokusov, aj prvých pokusov schválených úloh). Slová, ktoré mal žiak zle, daj znova v nových vetách. V admine je to stránka Chyby.
- Po `get_results` pozri obrázky, zhodnoť ich a zavolaj `review_test`. Políčka `manual` označ v `marks`. Pri `returned` napíš žiakovi krátku radu do `notes`.
