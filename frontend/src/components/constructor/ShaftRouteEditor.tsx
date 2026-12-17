"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import type {
  ShaftResourceSelection,
  ShaftRouteEdit,
  SteppedShaftReport,
} from "@/lib/constructor-types";
import { useConstructorStore } from "@/stores/constructor";

const resourceKey = ({ center_code, workholding }: ShaftResourceSelection) =>
  JSON.stringify([center_code, workholding]);

function ShaftRouteForm({ shaft, close }: {
  shaft: SteppedShaftReport;
  close: () => void;
}) {
  const existingEdit = useConstructorStore((store) => store.shaftRouteEdit);
  const setShaftRouteEdit = useConstructorStore((store) => store.setShaftRouteEdit);
  const [steps, setSteps] = useState<ShaftRouteEdit["steps"]>(() =>
    shaft.steps.map(({ step_id, setup_number }) => ({ step_id, setup_number })),
  );
  const [resources, setResources] = useState<ShaftRouteEdit["setup_resources"]>(
    () => existingEdit?.setup_resources ?? {},
  );
  const [error, setError] = useState<string | null>(null);
  const source = new Map(shaft.steps.map((step) => [step.step_id, step]));
  const setups = [...new Set(steps.map((step) => step.setup_number))];

  function move(index: number, by: number) {
    setSteps((current) => {
      const reordered = [...current];
      [reordered[index], reordered[index + by]] = [reordered[index + by], reordered[index]];
      return reordered;
    });
    setError(null);
  }

  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const groups = steps.filter((step, index) =>
      index === 0 || step.setup_number !== steps[index - 1].setup_number,
    );
    if (groups.length !== setups.length) {
      setError("Расположите переходы одного установа подряд.");
      return;
    }
    const setupResources = Object.fromEntries(
      setups.flatMap((number) => resources[number] ? [[number, resources[number]]] : []),
    );
    setShaftRouteEdit({ steps, setup_resources: setupResources });
    close();
  }

  return (
    <form onSubmit={apply} className="space-y-3 rounded-md border bg-white p-2.5 text-xs">
      <h3 className="font-semibold">Редактирование техмаршрута</h3>
      <ol className="divide-y rounded-md border">
        {steps.map((step, index) => (
          <li key={step.step_id} className="space-y-1 px-2 py-2">
            <p>{source.get(step.step_id)?.title}</p>
            {index > 0 && (
              <div className="flex items-center gap-1.5">
                <label className="flex items-center gap-1">
                  Установ
                  <input
                    type="number"
                    min={1}
                    step={1}
                    required
                    value={step.setup_number || ""}
                    className="w-14 rounded border px-1 py-1"
                    onChange={(event) => {
                      const value = Number(event.target.value);
                      setSteps((current) => current.map((item) =>
                        item.step_id === step.step_id ? { ...item, setup_number: value } : item,
                      ));
                      setError(null);
                    }}
                  />
                </label>
                <Button type="button" size="xs" variant="outline" disabled={index === 1}
                  aria-label={`Выше: ${source.get(step.step_id)?.title}`}
                  onClick={() => move(index, -1)}>↑</Button>
                <Button type="button" size="xs" variant="outline" disabled={index === steps.length - 1}
                  aria-label={`Ниже: ${source.get(step.step_id)?.title}`}
                  onClick={() => move(index, 1)}>↓</Button>
              </div>
            )}
          </li>
        ))}
      </ol>
      {setups.map((setup) => {
        const members = steps.filter((step) => step.setup_number === setup);
        const options = members.map((step) => source.get(step.step_id)?.resources.candidates ?? []);
        const common = new Map(
          options[0].filter((candidate) =>
            options.every((items) => items.some((item) => resourceKey(item) === resourceKey(candidate))),
          ).map((candidate) => [resourceKey(candidate), candidate]),
        );
        const selected = resources[setup];
        const value = selected ? resourceKey(selected) : "";
        return (
          <label key={setup} className="block space-y-1">
            <span>{setup === 0 ? "Ресурс отрезки" : `Ресурс установа ${setup}`}</span>
            <select className="block w-full rounded border px-1 py-1" value={value}
              onChange={(event) => {
                const choice = common.get(event.target.value);
                setResources((current) => {
                  const next = { ...current };
                  if (choice) {
                    next[setup] = { center_code: choice.center_code, workholding: choice.workholding };
                  } else {
                    delete next[setup];
                  }
                  return next;
                });
              }}>
              <option value="">Автоподбор по паспортам</option>
              {selected && !common.has(value) && (
                <option value={value}>{selected.center_code} · требуется проверка</option>
              )}
              {[...common].map(([key, candidate]) => (
                <option key={key} value={key}>{candidate.center_name} · {candidate.workholding}</option>
              ))}
            </select>
          </label>
        );
      })}
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <Button size="xs" type="submit">Применить маршрут</Button>
        <Button size="xs" type="button" variant="outline" onClick={close}>Отмена</Button>
      </div>
    </form>
  );
}

export function ShaftRouteEditor({ shaft }: { shaft: SteppedShaftReport }) {
  const [open, setOpen] = useState(false);
  const override = useConstructorStore((store) => store.shaftRouteEdit);
  const setShaftRouteEdit = useConstructorStore((store) => store.setShaftRouteEdit);
  return open ? <ShaftRouteForm shaft={shaft} close={() => setOpen(false)} /> : (
    <div className="flex flex-wrap gap-2">
      <Button type="button" size="xs" variant="outline" onClick={() => setOpen(true)}>
        Редактировать техмаршрут
      </Button>
      {override && (
        <Button type="button" size="xs" variant="outline" onClick={() => setShaftRouteEdit(null)}>
          Восстановить автоматический маршрут
        </Button>
      )}
    </div>
  );
}
