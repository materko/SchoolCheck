# Školské úlohy – pokyny pre Claude

## Projekt

- Aplikácia beží v Dockeri. Tablet ju otvorí v Chrome.
- Claude cez MCP vytvára testy a číta odpovede. Pozri `HANDOFF.md` pre históriu a rozhodnutia.
- Text testu píš po slovensky, s diakritikou a jednoducho.

## Štruktúra

- `app/server.py` – jeden proces: MCP (`/mcp`), REST pre tablet (`/api/...`), statické súbory.
- `app/markup.py` – parser formátu testu a hodnotenie odpovedí. `FORMAT_HELP` je zdroj pravdy pre formát.
- `app/static/index.html` – celá aplikácia pre tablet. Čistý JavaScript, bez build kroku.
- `tests/smoke_test.py` – test celého toku proti bežiacemu serveru.
- `examples/` – hotové texty testov.

## Príkazy

- Lokálne spustenie: `cd app && DATA_DIR=./data APP_TOKEN=test PORT=8080 python server.py`
- Test: `SKOLSKE_ULOHY_TOKEN=test python tests/smoke_test.py` (prázdna databáza)
- Docker: `docker compose up -d --build`

## Pravidlá

- Kľúč odpovedí nikdy neposielaj do tabletu pred odovzdaním. `/api/tests/{id}` posiela iba `lines` bez odpovedí.
- `mcp` je pripnuté na `>=1.20,<2`. Verzia 2 premenovala `FastMCP` na `MCPServer`. Prechod na v2 je samostatná úloha.
- ID políčok sú poradové (`p1`, `p2`, …). Zmena poradia značiek v texte testu mení ID.
- Odpoveď písaná prstom má stav `manual`. Server ju neopraví sám.
- Pred `create_test` skontroluj správnosť každej odpovede v kľúči. Pri vybraných slovách skontroluj aj dĺžne (ý/í).
- Po `get_results` pozri obrázky, zhodnoť ich a povedz rodičovi výsledok.
