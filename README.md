# ⚡ eos_ua — Electricity Outage Schedule – Ukraine

![Sync Status](https://img.shields.io/github/actions/workflow/status/oldevnet/eos_ua/update-all-sync.yml?label=Orchestrator%20Sync&style=for-the-badge)
![Regions](https://img.shields.io/badge/Regions-Vinnytsia%20%7C%20Volyn%20%7C%20Kirovohrad%20%7C%20Mykolaiv%20%7C%20Sumy%20%7C%20Chernivtsi-blue?style=for-the-badge)![Trigger](https://img.shields.io/badge/Trigger-External%20Cron%20%2F%20API-orange?style=for-the-badge)
![Banner](assets/banner.jpeg)

Система автоматичного парсингу, оновлення та рендерингу графіків погодинних відключень електроенергії (ГПВ) для регіональних операторів системи розподілу України.

---

## 🌍 Активні регіони

| Регіон | Оператор | Workflow | Статус |
| :--- | :--- | :--- | :---: |
| **Вінницька область** | АТ «Вінницяобленерго» | `update-all-sync-vinnytsia.yml` | 🟢 Активний |
| **Волинська область** | ПрАТ «Волиньобленерго» | `update-all-sync-volyn.yml` | 🟢 Активний |
| **Кіровоградська область** | ПрАТ «Кіровоградобленерго» | `update-all-sync-kirovohrad.yml` | 🟢 Активний |
| **Миколаївська область** | АТ «Миколаївобленерго» | `update-all-sync-mykolaiv.yml` | 🟢 Активний |
| **Сумська область** | АТ «Сумиобленерго» | `update-all-sync-sumy.yml` | 🟢 Активний |
| **Чернівецька область** | АТ «Чернівціобленерго» | `update-all-sync-chernivtsi.yml` | 🟢 Активний |


---

## 🔗 Парсери інших регіонів України

Якщо ви шукаєте графіки для інших областей, зверніть увагу на суміжні проєкти спільноти:

| Репозиторій | Оператори / Регіони |
| :--- | :--- |
| **[yaroslav2901/OE_OUTAGE_DATA](https://github.com/yaroslav2901/OE_OUTAGE_DATA)** | Житомиробленерго<br> Закарпаттяобленерго<br> Запоріжжяобленерго<br> Львівобленерго<br> Тернопільобленерго<br> Хмельницькобленерго<br> Харківобленерго<br> Черкасиобленерго<br> Чернігівобленерго<br> Полтаваобленерго<br> Прикарпаттяобленерго<br> Рівнеобленерго |
| **[uapowerguardkit/outage-data-ua](https://github.com/uapowerguardkit/outage-data-ua)** | ДТЕК:<br>&nbsp;&nbsp;&nbsp;-&nbsp;м.Київ <br>&nbsp;&nbsp;&nbsp;-&nbsp;Київська область <br>&nbsp;&nbsp;&nbsp;-&nbsp;Дніпропетровська область <br>&nbsp;&nbsp;&nbsp;-&nbsp;Одеська область |
| **[szheliab/DNIPRO_CEK_PARSER](https://github.com/szheliab/DNIPRO_CEK_PARSER)** | ЦЕК м.Дніпро |

---

## 🔌 Сервіси, що використовують дані `eos_ua`

Дані цього репозиторію вже інтегровані та використовуються в таких сервісах і проєктах:

- **[СвітлоБот](https://svitlobot.in.ua/)** — моніторинг наявності електроенергії та сповіщення.
- **[@DtekSchedulePowerOutSenderBot](https://t.me/DtekSchedulePowerOutSenderBot)** — Telegram-бот для сповіщень про графіки відключень.
- **[ha-svitlo-yeah](https://github.com/ALERTua/ha-svitlo-yeah)** — інтеграція графіків відключень для Home Assistant.
- **[vmykaiko.com.ua](https://vmykaiko.com.ua/)** — сервіс відстеження та інформування про графіки відключень.
- **[miyinvertor.com.ua](https://miyinvertor.com.ua/)** — сервіс для моніторингу та роботи з даними про відключення електроенергії.

> 💡 **Відкритість даних:** Репозиторій відкритий для вільного використання сторонніми розробниками, ботами та сервісами моніторингу. Якщо ви інтегрували `eos_ua` у свій проєкт — повідомте в чаті підтримки або створіть Issue / Pull Request, щоб додати його до цього списку.

---

## ⚙️ Як працюють поточні скрипти та workflow

1. **Зовнішній запуск (Cron API):** зовнішній планувальник надсилає `POST`-запит до GitHub API (`workflow_dispatch`), ініціюючи головний оркестратор.
2. **Оркестратор (`Orchestrator Sync All Regions`):** координує одночасний запуск регіональних процесів оновлення:
   - `vinnytsia` — викликає `update-all-sync-vinnytsia.yml`
   - `volyn` — викликає `update-all-sync-volyn.yml`
   - `kirovohrad` — викликає `update-all-sync-kirovohrad.yml`
   - `mykolaiv` — викликає `update-all-sync-mykolaiv.yml`
   - `sumy` — викликає `update-all-sync-sumy.yml`
   - `chernivtsi` — викликає `update-all-sync-chernivtsi.yml`

3. **Парсинг та обробка даних:** скрипти опитують джерела обленерго, отримують актуальні черги та години відключень і приводять їх до структурованого формату.
4. **Рендеринг графіків:** генератори формують візуальні зображення/картки графіків на основі спарсених розкладів.
5. **Синхронізація з репозиторієм:** оновлені дані та зрендерені графіки автоматично зберігаються (комітяться) у гілку репозиторію.

---

## 🚀 Параметри запиту для зовнішнього Cron

- **Method:** `POST`
- **URL:**
  ```text
  [https://api.github.com/repos/ВЛАСНИК/eos_ua/actions/workflows/НАЗВА_ФАЙЛУ_ОРКЕСТРАТОРА.yml/dispatches](https://api.github.com/repos/ВЛАСНИК/eos_ua/actions/workflows/НАЗВА_ФАЙЛУ_ОРКЕСТРАТОРА.yml/dispatches)
