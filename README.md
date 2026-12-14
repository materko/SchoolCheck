# Školské úlohy

Webová aplikácia pre tablet. Claude do nej cez MCP pošle test. Dieťa test vypracuje prstom, tlačidlami alebo na klávesnici. Claude potom cez MCP načíta odpovede aj obrázky písma.

## Spustenie (Docker)

1. Skopíruj priečinok `skolske-ulohy` na počítač alebo server s Dockerom.
2. Vygeneruj token príkazom `openssl rand -hex 16`.
3. Vytvor vedľa `docker-compose.yml` súbor `.env` s jedným riadkom `APP_TOKEN=<token>`.
4. Spusti `docker compose up -d --build`.
5. Otvor `http://<IP-servera>:8080` a skontroluj, že sa zobrazí „Moje úlohy“.

Databáza je v Docker volume `ulohy-data`. Volume ostane aj po `docker compose down`.

## Tablet (Android)

1. Pripoj tablet do rovnakej Wi-Fi siete ako server.
2. V Chrome otvor `http://<IP-servera>:8080`.
3. V menu Chrome vyber „Pridať na plochu“.
4. Aplikácia sa otvorí z ikony na ploche.

Rozpracovaný test ostane uložený v tablete. Dieťa ho môže dokončiť neskôr.

## Pohľad rodiča

Otvor `http://<IP-servera>:8080/?rodic&t=<APP_TOKEN>`. Uvidíš správne odpovede aj pri testoch, kde dieťa výsledok nevidí.

## Pripojenie ku Claude

MCP adresa je `http://<IP-servera>:8080/mcp`. Server chce hlavičku `Authorization: Bearer <APP_TOKEN>`.

**Claude Code.** Vytvor v tomto priečinku súbor `.mcp.json`:

```json
{
  "mcpServers": {
    "skolske-ulohy": {
      "type": "http",
      "url": "${SKOLSKE_ULOHY_URL:-http://localhost:8080}/mcp",
      "headers": { "Authorization": "Bearer ${SKOLSKE_ULOHY_TOKEN}" }
    }
  }
}
```

Pred spustením `claude` nastav dve premenné prostredia:

```bash
export SKOLSKE_ULOHY_URL=http://192.168.1.50:8080
export SKOLSKE_ULOHY_TOKEN=<APP_TOKEN>
```

**Claude Desktop.** Pridaj server do `claude_desktop_config.json` cez most `mcp-remote` (potrebuje Node.js):

```json
{
  "mcpServers": {
    "skolske-ulohy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://192.168.1.50:8080/mcp", "--allow-http",
               "--header", "Authorization:Bearer ${SKOLSKE_ULOHY_TOKEN}"],
      "env": { "SKOLSKE_ULOHY_TOKEN": "<APP_TOKEN>" }
    }
  }
}
```

**claude.ai (web, mobil).** Vlastný konektor potrebuje verejnú HTTPS adresu. Domáci server túto adresu nemá. Použi napríklad Tailscale Funnel alebo Cloudflare Tunnel a nastav silný `APP_TOKEN`.

Poznámka: Firemný notebook s VPN často nevidí domácu sieť. Firemná správa môže pridanie vlastného MCP servera zakázať. Použi súkromný počítač.

## MCP nástroje

| Nástroj | Čo robí |
|---|---|
| `create_test(title, content, show_results=True)` | Vytvorí test. Test sa hneď zobrazí v tablete. |
| `list_tests()` | Vypíše testy, stav a skóre. |
| `get_test(test_id)` | Vráti pôvodný text testu. |
| `get_results(test_id, include_images=True)` | Vráti odpovede, kľúč, stav a obrázky písma. |
| `reopen_test(test_id)` | Zmaže odpovede. Dieťa môže test vypracovať znova. |
| `delete_test(test_id)` | Zmaže test aj odpovede. |

## Formát textu testu

```
# Nadpis              -> nadpis
3 · 4 = [12]          -> políčko, správna odpoveď 12 (prst alebo klávesnica)
[12|dvanásť]          -> viac správnych odpovedí
[?]                   -> políčko bez kľúča, kontroluje rodič
b{i|*y}t              -> tlačidlá i / y, hviezdička označuje správnu voľbu
{i|y|í|*ý}            -> viac volieb
[[Napíš vetu.]]       -> veľká plocha na písanie prstom (kontroluje rodič)
prázdny riadok        -> medzera
```

Odpoveď napísanú prstom server neopraví sám. Stav takej odpovede je „na kontrolu“. Claude alebo rodič ju skontroluje podľa obrázka.

Príklady testov sú v priečinku `examples/`.

## Vývoj bez Dockera

```bash
pip install -r requirements.txt
cd app && DATA_DIR=./data APP_TOKEN=test PORT=8080 python server.py
python tests/smoke_test.py    # v druhom termináli
```
