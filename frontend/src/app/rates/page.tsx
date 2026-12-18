"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { ProjectSections } from "@/components/navigation/ProjectSections";
import { AuxiliarySection } from "@/components/rates/AuxiliarySection";
import { CapacitySection } from "@/components/rates/CapacitySection";
import { CoefficientsSection } from "@/components/rates/CoefficientsSection";
import { CooperationSection } from "@/components/rates/CooperationSection";
import { DrillingSection } from "@/components/rates/DrillingSection";
import { MeshOperationForm } from "@/components/rates/MeshOperationForm";
import { OperationsSection } from "@/components/rates/OperationsSection";
import { RouteEquipmentSection } from "@/components/rates/RouteEquipmentSection";
import { ResourceCalendarSection } from "@/components/rates/ResourceCalendarSection";
import { CostPoliciesSection, SplitCenterProfilesSection } from "@/components/rates/SeparateCostSettings";
import { SandboxSection } from "@/components/rates/SandboxSection";
import { WorkCentersSection } from "@/components/rates/WorkCentersSection";
import { Card } from "@/components/ui/card";
import { buttonVariants } from "@/components/ui/button";
import { ApiError, apiFetch } from "@/lib/api";
import { DEMO_REPORTS } from "@/lib/route-demo";
import type {
  AuxiliaryOperation,
  CapacityLoadRow,
  CoefficientRow,
  CooperationService,
  DrillingRate,
  NsiAuditRow,
  OperationRow,
  WorkCenterRow,
} from "@/lib/types";
import { useAuthStore } from "@/stores/auth";

/** P4: строка формулы движка под описанием секции (costing.py). */
function Formula({ children }: { children: string }) {
  return (
    <p className="mb-4 rounded border border-zinc-200 bg-zinc-50 px-2 py-1 font-mono text-xs text-zinc-600">
      {children}
    </p>
  );
}

export default function RatesPage() {
  const router = useRouter();
  const token = useAuthStore((s) => s.token);
  const hydrated = useAuthStore((s) => s.hydrated);
  const user = useAuthStore((s) => s.user);
  const logout = useAuthStore((s) => s.logout);
  const [operations, setOperations] = useState<OperationRow[]>([]);
  const [centers, setCenters] = useState<WorkCenterRow[]>([]);
  const [coefficients, setCoefficients] = useState<CoefficientRow[]>([]);
  const [auxiliary, setAuxiliary] = useState<AuxiliaryOperation[]>([]);
  const [drilling, setDrilling] = useState<DrillingRate[]>([]);
  const [cooperation, setCooperation] = useState<CooperationService[]>([]);
  const [capacity, setCapacity] = useState<CapacityLoadRow[]>([]);
  const [audit, setAudit] = useState<NsiAuditRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const isAdmin = user?.role === "ADMIN";

  const load = useCallback(async () => {
    if (!token) return;
    try {
      const [ops, wcs, coefs, aux, drill, coop, cap, log] = await Promise.all([
        apiFetch<OperationRow[]>("/operations", token),
        apiFetch<WorkCenterRow[]>("/work-centers", token),
        apiFetch<CoefficientRow[]>("/coefficients", token),
        apiFetch<AuxiliaryOperation[]>("/auxiliary-operations", token),
        apiFetch<DrillingRate[]>("/drilling-rates", token),
        apiFetch<CooperationService[]>("/cooperation-services", token),
        apiFetch<CapacityLoadRow[]>("/capacity", token),
        apiFetch<NsiAuditRow[]>("/nsi-audit?limit=20", token),
      ]);
      setOperations(ops);
      setCenters(wcs);
      setCoefficients(coefs);
      setAuxiliary(aux);
      setDrilling(drill);
      setCooperation(coop);
      setCapacity(cap);
      setAudit(log);
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        logout();
        router.replace("/login?next=/rates");
        return;
      }
      setError(err instanceof Error ? err.message : "Ошибка загрузки");
    }
  }, [token, logout, router]);

  useEffect(() => {
    if (!hydrated) return;
    if (!token) {
      router.replace("/login?next=/rates");
      return;
    }
    void load();
  }, [hydrated, token, router, load]);

  const run = async (action: () => Promise<unknown>) => {
    try {
      await action();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка сохранения");
    }
  };

  return (
    <div className="min-h-screen bg-zinc-50">
      <header className="border-b bg-white">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-3 px-6 py-4">
          <h1 className="text-lg font-semibold">
            Нормативы: операции · станки · коэффициенты · сверление
          </h1>
          <div className="flex items-center gap-3 text-sm text-zinc-600">
            <a href="/tools" className="rounded-md border px-3 py-1.5 hover:bg-zinc-100">
              ← Инструмент
            </a>
            <span>
              {user?.email} · {user?.role}
            </span>
            <ProjectSections />
            <button
              type="button"
              className="rounded-md border px-3 py-1.5 hover:bg-zinc-100"
              onClick={() => {
                logout();
                router.replace("/login");
              }}
            >
              Выйти
            </button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-5xl space-y-8 px-6 py-8">
        <nav aria-label="Разделы нормативов" className="flex flex-wrap gap-2 text-sm">
          {[
            ["#work-centers", "Оборудование, паспорта и ставки"],
            ["#cost-policies", "Политика раздельного расчёта"],
            ["/rates/t1-planning", "Плановые нормы и ставки T1"],
            ["#capacity", "Загрузка APS"],
            ["#resource-calendar", "Ресурсный календарь"],
            ["#report-demos", "Демо и тестовые нормативы"],
          ].map(([href, label]) => (
            <Link key={href} href={href} className="rounded-md border bg-white px-3 py-1.5 hover:bg-zinc-100">{label}</Link>
          ))}
        </nav>
        {error && (
          <p className="rounded-md border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700">
            {error}
          </p>
        )}

        <Card className="p-4">
          <h2 className="mb-1 font-semibold">Операции и производительность</h2>
          <p className="mb-1 text-sm text-zinc-500">
            Tпз — базовая наладка; Q — съём металла (черновая), S —
            производительность (чистовая). Базовые значения для ISO-группы P
            (Сталь 45); другие материалы масштабируются Kq/Ks.
          </p>
          <Formula>
            t_черн = V_съём / (Q × Kq) · t_чист = A / (S × Ks) × KIT —
            стоимость: C_обр = Σ To_i × R_i
          </Formula>
          <OperationsSection
            operations={operations}
            isAdmin={isAdmin}
            onSaveSetup={(id, setup) =>
              run(() =>
                apiFetch<OperationRow>(`/operations/${id}`, token!, {
                  method: "PATCH",
                  body: { setup_time_base_min: setup },
                }),
              )
            }
            onSaveRate={(id, q, s) =>
              run(() =>
                apiFetch(`/operation-rates/${id}`, token!, {
                  method: "PATCH",
                  body: { q_rough_cm3_min: q, s_finish_dm2_min: s },
                }),
              )
            }
          />
          {isAdmin && token && (
            <MeshOperationForm operations={operations} centers={centers} onSave={(body) =>
              run(() => apiFetch("/operations", token, { method: "POST", body }))
            } />
          )}
        </Card>

        <Card id="work-centers" className="p-4">
          <h2 className="mb-1 font-semibold">Перечень оборудования</h2>
          <p className="mb-1 text-sm text-zinc-500">
            Для подбора станка в техмаршрут заполните паспорт применимости ниже.
            При расчёте по группе используется минимальная ставка активного центра.
          </p>
          <Formula>
            C_обр = Σ To_i × R_i + Tпз × R / партия · Цена = Себест × (1 +
            Маржа% × Kmargin / 100)
          </Formula>
          <WorkCentersSection
            centers={centers}
            isAdmin={isAdmin}
            token={token}
            canBind={isAdmin || user?.role === "TECHNOLOGIST"}
            onChanged={() => void load()}
            onAdd={async (body) => {
              const created = await apiFetch<WorkCenterRow>("/work-centers", token, {
                method: "POST", body,
              });
              setCenters((rows) => [...rows, created]);
              void load();
            }}
            onSave={async (id, body) => {
              const updated = await apiFetch<WorkCenterRow>(`/work-centers/${id}`, token, {
                method: "PATCH", body,
              });
              setCenters((rows) => rows.map((row) => row.id === id ? updated : row));
              void load();
            }}
            onDelete={async (id) => {
              await apiFetch<void>(`/work-centers/${id}`, token, { method: "DELETE" });
              setCenters((rows) => rows.filter((row) => row.id !== id));
              void load();
            }}
          />
          <RouteEquipmentSection
            centers={centers}
            isAdmin={isAdmin}
            token={token}
            onSave={async (id, capabilities) => {
              const updated = await apiFetch<WorkCenterRow>("/work-centers/" + id, token!, {
                method: "PATCH",
                body: { route_capabilities: capabilities },
              });
              setCenters((rows) => rows.map((row) => row.id === id ? updated : row));
              void load();
            }}
          />
          <SplitCenterProfilesSection centers={centers} isAdmin={isAdmin}
            save={async (id, profile) => {
              const updated = await apiFetch<WorkCenterRow>(`/work-centers/${id}`, token!, {
                method: "PATCH", body: { split_cost_profile: profile },
              });
              setCenters((rows) => rows.map((row) => row.id === id ? updated : row));
              void load();
            }} />
        </Card>

        {token && <Card id="cost-policies" className="p-4"><CostPoliciesSection token={token} isAdmin={isAdmin} /></Card>}

        {token && (
          <Card id="report-demos" className="gap-3 p-4">
            <h2 className="font-semibold">Демо и тестовые нормативы</h2>
            <div className="flex flex-wrap gap-2">
              {Object.values(DEMO_REPORTS).map(({ href, label }) => (
                <Link key={href} href={href} className={buttonVariants({ size: "sm", variant: "outline" })}>
                  {label}
                </Link>
              ))}
            </div>
          </Card>
        )}

        <Card className="p-4">
          <h2 className="mb-1 font-semibold">Коэффициенты</h2>
          <p className="mb-1 text-sm text-zinc-500">
            Множители за квалитет (KIT/Ra) и геометрию (тонкостенность,
            прерывистость резания).
          </p>
          <Formula>
            KIT = max по допускам фич маршрута · t_чист × KIT (жёсткий допуск
            удлиняет чистовую обработку)
          </Formula>
          <CoefficientsSection
            coefficients={coefficients}
            isAdmin={isAdmin}
            onSave={(id, multiplier) =>
              run(() =>
                apiFetch<CoefficientRow>(`/coefficients/${id}`, token!, {
                  method: "PATCH",
                  body: { multiplier },
                }),
              )
            }
          />
        </Card>

        <Card className="p-4">
          <h2 className="mb-1 font-semibold">Песочница норматива</h2>
          <p className="mb-4 text-sm text-zinc-500">
            Проверьте, как изменение Q/S, ставки минуты, KIT или подачи
            сверления повлияет на цену эталонной детали —{" "}
            <b>до сохранения</b> в справочник. Ничего не записывается: подмена
            живёт только внутри пробного расчёта.
          </p>
          <SandboxSection
            token={token!}
            operations={operations}
            centers={centers}
            drilling={drilling}
          />
        </Card>

        <Card className="p-4">
          <h2 className="mb-1 font-semibold">Вспомогательные операции</h2>
          <p className="mb-4 text-sm text-zinc-500">
            Фиксированное время × трудовая ставка (слесарка, ОТК, маркировка).
            Неактивные не попадают в расчёт.
          </p>
          <AuxiliarySection
            operations={auxiliary}
            isAdmin={isAdmin}
            onSave={(id, time, rate, isActive) =>
              run(() =>
                apiFetch<AuxiliaryOperation>(
                  `/auxiliary-operations/${id}`,
                  token!,
                  {
                    method: "PATCH",
                    body: {
                      fixed_time_min: time,
                      rate_per_min: rate,
                      is_active: isActive,
                    },
                  },
                ),
              )
            }
          />
        </Card>

        <Card className="p-4">
          <h2 className="mb-1 font-semibold">Подачи сверления по Ø</h2>
          <p className="mb-1 text-sm text-zinc-500">
            Скорость подачи сверла по диапазонам диаметров для тв. сплава и
            HSS (drill_type в HOLE_ARRAY).
          </p>
          <Formula>t_сверл = Σ L_i / подача(Ø_i) — по диапазону диаметра</Formula>
          <DrillingSection
            rates={drilling}
            isAdmin={isAdmin}
            onSave={(id, carbide, hss) =>
              run(() =>
                apiFetch<DrillingRate>(`/drilling-rates/${id}`, token!, {
                  method: "PATCH",
                  body: {
                    carbide_feed_mm_min: carbide,
                    hss_feed_mm_min: hss,
                  },
                }),
              )
            }
          />
        </Card>

        <Card className="p-4">
          <h2 className="mb-1 font-semibold">Кооперация (подрядчики)</h2>
          <p className="mb-4 text-sm text-zinc-500">
            Цены подрядчиков: термообработка за кг, гальваника за дм², лазер
            за пог. м. MOQ — минимальная партия услуги.
          </p>
          <CooperationSection
            services={cooperation}
            isAdmin={isAdmin}
            onCreate={(form) =>
              run(() =>
                apiFetch<CooperationService>("/cooperation-services", token!, {
                  method: "POST",
                  body: form,
                }),
              )
            }
            onUpdate={(id, price, minLot) =>
              run(() =>
                apiFetch<CooperationService>(
                  `/cooperation-services/${id}`,
                  token!,
                  {
                    method: "PATCH",
                    body: { price_per_unit: price, min_lot_qty: minLot },
                  },
                ),
              )
            }
            onDelete={(id) =>
              run(() =>
                apiFetch<void>(`/cooperation-services/${id}`, token!, {
                  method: "DELETE",
                }),
              )
            }
          />
        </Card>
        <Card id="capacity" className="p-4">
          <h2 className="mb-1 font-semibold">Загрузка станков (APS)</h2>
          <p className="mb-4 text-sm text-zinc-500">
            Фонд и занятые минуты задаются на один горизонт для каждой группы.
            Раздельный отчёт показывает добавку партии и загрузку по группам назначенных станков.
            Kmargin применяется в интегральной смете.
          </p>
          <CapacitySection
            rows={capacity}
            groups={[...new Set(centers.filter((center) => center.is_active).map((center) => center.group_code))].sort()}
            isAdmin={isAdmin}
            onSave={async (id, values) => {
              const { work_center_group, ...loadValues } = values;
              const row = await apiFetch<CapacityLoadRow>(id == null ? "/capacity" : `/capacity/${id}`, token!, {
                method: id == null ? "POST" : "PATCH",
                body: id == null ? { work_center_group, ...loadValues } : loadValues,
              });
              setCapacity((current) => [...current.filter((item) => item.id !== row.id), row]
                .sort((a, b) => a.work_center_group.localeCompare(b.work_center_group)));
              void load();
            }}
          />
        </Card>
        <Card id="resource-calendar" className="p-4">
          <h2 className="mb-3 font-semibold">Ресурсный календарь</h2>
          <ResourceCalendarSection centers={centers.filter((center) => center.is_active)} />
        </Card>
        <Card className="p-4">
          <h2 className="mb-1 font-semibold">История изменений НСИ</h2>
          <p className="mb-2 text-sm text-zinc-500">
            Кто, когда и что менял в справочниках: ставки, коэффициенты,
            корзины, лимиты станков (audit trail; в КП дополнительно
            действует заморозка rates_snapshot).
          </p>
          {audit.length === 0 ? (
            <p className="text-sm text-zinc-400">Изменений пока нет.</p>
          ) : (
            <ul className="space-y-1 text-xs text-zinc-600">
              {audit.map((row) => (
                <li key={row.id} className="flex flex-wrap gap-2">
                  <span className="tabular-nums text-zinc-400">
                    {new Date(row.created_at).toLocaleString("ru-RU")}
                  </span>
                  <span className="font-medium">{row.user_email || "—"}</span>
                  <span>
                    {row.entity}
                    {row.entity_id != null ? `#${row.entity_id}` : ""}
                  </span>
                  <code className="rounded bg-zinc-100 px-1 text-[11px]">
                    {JSON.stringify(row.changes)}
                  </code>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </main>
    </div>
  );
}
