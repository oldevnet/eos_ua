# ⚡ eos_ua — Electricity Outage Schedule – Ukraine

![Sync Status](https://img.shields.io/github/actions/workflow/status/oldevnet/eos_ua/update-all-sync.yml?label=Orchestrator%20Sync&style=for-the-badge)
![Regions](https://img.shields.io/badge/Regions-Vinnytsia%20%7C%20Kirovohrad-blue?style=for-the-badge)
![Trigger](https://img.shields.io/badge/Trigger-External%20Cron%20%2F%20API-orange?style=for-the-badge)

![Banner](assets/banner.jpeg)

Система автоматичного парсингу, оновлення та рендерингу графіків погодинних відключень електроенергії (ГПВ) для регіональних операторів системи розподілу України.

---

## 🌍 Активні регіони

| Регіон | Оператор | Workflow | Статус |
| :--- | :--- | :--- | :---: |
| **Вінницька область** | АТ «Вінницяобленерго» | `update-all-sync-vinnytsia.yml` | 🟢 Активний |
| **Кіровоградська область** | ПрАТ «Кіровоградобленерго» | `update-all-sync-kirovohrad.yml` | 🟢 Активний |

---

## ⚙️ Як працюють поточні скрипти та workflow

1. **Зовнішній запуск (Cron API):** зовнішній планувальник надсилає `POST`-запит до GitHub API (`workflow_dispatch`), ініціюючи головний оркестратор.
2. **Оркестратор (`Orchestrator Sync All Regions`):** координує одночасний запуск регіональних процесів оновлення:
   * `vinnytsia` — викликає `update-all-sync-vinnytsia.yml`
   * `kirovohrad` — викликає `update-all-sync-kirovohrad.yml`
3. **Парсинг та обробка даних:** скрипти опитують джерела обленерго, отримують актуальні черги та години відключень і приводять їх до структурованого формату.
4. **Рендеринг графіків:** генератори формують візуальні зображення/картки графіків на основі спарсених розкладів.
5. **Синхронізація з репозиторієм:** оновлені дані та зрендерені графіки автоматично зберігаються (комітяться) у гілку репозиторію.

---

## 🚀 Параметри запиту для зовнішнього Cron

* **Method:** `POST`
* **URL:**
  ```text
  [https://api.github.com/repos/ВЛАСНИК/eos_ua/actions/workflows/НАЗВА_ФАЙЛУ_ОРКЕСТРАТОРА.yml/dispatches](https://api.github.com/repos/ВЛАСНИК/eos_ua/actions/workflows/НАЗВА_ФАЙЛУ_ОРКЕСТРАТОРА.yml/dispatches)

💬 Підтримка проєкту<br>
Приєднуйтесь до чату підтримки та обговорення в Telegram:<br> [![Telegram Support](https://img.shields.io/badge/Telegram-Підтримка%20проєкту-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/+1HnfitZGacg4Mzk6)
