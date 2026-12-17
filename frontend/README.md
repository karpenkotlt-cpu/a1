This is a [Next.js](https://nextjs.org) project bootstrapped with [`create-next-app`](https://nextjs.org/docs/app/api-reference/cli/create-next-app).

## Getting Started

First, run the development server:

```bash
npm run dev / & .venv\Scripts\python.exe -m uvicorn
# or
yarn dev
# or
pnpm dev
# or
bun dev
```

Open [http://localhost:3000](http://localhost:3000) with your browser to see the result.

You can start editing the page by modifying `app/page.tsx`. The page auto-updates as you edit the file.

This project uses [`next/font`](https://nextjs.org/docs/app/building-your-application/optimizing/fonts) to automatically optimize and load [Geist](https://vercel.com/font), a new font family for Vercel.

## Редактор

Установите SolidCraft с CLI: подходит любая версия, API проверяет её построением пробной модели, а не номером. Выполните команды из корня проекта.

```powershell
.\backend\scripts\download_solidcraft_web.ps1
.\start.ps1
```

Скрипт проверяет SHA-256 и устанавливает официальный веб-редактор в `frontend/public/cad-editor`: без параметров — сборку под версию установленного CLI, иначе `-Version X.Y.Z`. Модель, собранную CLI, открывает редактор той же версии, если его сборка установлена, иначе базовый из `frontend/cad-editor.json`. Next.js обслуживает редактор и конструктор с одного origin. API находит `solidcraft-cli.exe` по `APP_SOLIDCRAFT_CLI_BIN` в `backend/.env`, в `PATH` или в стандартных каталогах Windows.

В конструкторе нажмите «Новая деталь», постройте её в SolidCraft из параметров, эскизов и CAD-операций и выберите «Передать в расчёт». Для расчёта редактор передаёт одну замкнутую деталь и её историю построения.

На вкладке «SCAD» доступны ползунки, редактирование кода OpenSCAD и автоматический предпросмотр. Кнопка «Открыть в редакторе» строит редактируемую историю SolidCraft из поддерживаемого исходника. Для неподдерживаемой конструкции редактор показывает сообщение с позицией в коде. Расчётный STL создаётся при передаче модели в расчёт.

Редактируемые версии хранятся в `backend/app_data/cad`, расчётные сетки в `backend/app_data/stl`. Для восстановления сохранённых КП нужны оба каталога.

## Learn More

To learn more about Next.js, take a look at the following resources:

- [Next.js Documentation](https://nextjs.org/docs) - learn about Next.js features and API.
- [Learn Next.js](https://nextjs.org/learn) - an interactive Next.js tutorial.

You can check out [the Next.js GitHub repository](https://github.com/vercel/next.js) - your feedback and contributions are welcome!

## Deploy on Vercel

The easiest way to deploy your Next.js app is to use the [Vercel Platform](https://vercel.com/new?utm_medium=default-template&filter=next.js&utm_source=create-next-app&utm_campaign=create-next-app-readme) from the creators of Next.js.

Check out our [Next.js deployment documentation](https://nextjs.org/docs/app/building-your-application/deploying) for more details.
