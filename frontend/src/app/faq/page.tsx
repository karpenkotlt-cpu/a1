import Link from "next/link";

import { ProjectPageHeader } from "@/components/navigation/ProjectPageHeader";

const questions = [
  {
    title: "Где найти сохранённый расчёт?",
    answer: "В журнале «Сохранённые расчёты» можно открыть КП в конструкторе или посмотреть его отчёт. Фильтр по режиму помогает найти интегральные и раздельные расчёты.",
    href: "/quotes", label: "Сохранённые расчёты",
  },
  {
    title: "Когда доступен раздельный расчёт?",
    answer: "В конструкторе выберите материал и задайте простой ступенчатый вал T1 в OpenSCAD. После распознавания модели доступен раздельный режим. При нехватке обязательных норм или ставок можно сохранить черновик с известными затратами.",
    href: "/constructor", label: "Конструктор",
  },
  {
    title: "Как сохранить отчёт в Excel или PDF?",
    answer: "Откройте отчёт сохранённого КП. Кнопка XLSX скачивает таблицу. В печатной форме можно выбрать сохранение в PDF в диалоге браузера.",
    href: "/quotes", label: "Перейти к расчётам",
  },
  {
    title: "Как посмотреть доступные окна станков?",
    answer: "Смены и занятость станков доступны в ресурсном календаре. Для сохранённого раздельного КП календарный план открывается в разделе «Время» отчёта. Технолог и администратор могут подтвердить бронь после размещения всей партии.",
    href: "/rates#resource-calendar", label: "Ресурсный календарь",
  },
  {
    title: "Где посмотреть плановые ставки T1?",
    answer: "В плановом наборе для Самарской области приведены значения, условия применения и ссылки на источники для проверки технологом.",
    href: "/rates/t1-planning", label: "Плановые нормы и ставки T1",
  },
  {
    title: "Как сообщить о неточности в расчёте?",
    answer: "В «Поддержке» найдите КП по названию или номеру и откройте его замечания. Выберите раздел отчёта и опишите неточность. Там же появятся статус и ответ.",
    href: "/support", label: "Поддержка",
  },
] as const;

export default function FaqPage() {
  return (
    <div className="min-h-screen bg-zinc-50 text-zinc-900">
      <ProjectPageHeader title="Вопросы и ответы" />
      <main className="mx-auto max-w-5xl px-4 py-6 sm:px-6">
        <div className="divide-y rounded-lg border bg-white">
          {questions.map(({ title, answer, href, label }) => (
            <details key={title} className="px-4 py-3">
              <summary className="cursor-pointer list-item font-medium">{title}</summary>
              <p className="mt-2 text-sm text-zinc-700">{answer}</p>
              <Link href={href} className="mt-2 inline-block text-sm text-sky-800 underline underline-offset-2">
                {label}
              </Link>
            </details>
          ))}
        </div>
      </main>
    </div>
  );
}
