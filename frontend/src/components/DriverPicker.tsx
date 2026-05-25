import { useEffect, useMemo, useRef, useState } from "react";
import { Search, Pencil, User2 } from "lucide-react";
import { driversApi } from "../api/endpoints";
import type { Driver } from "../types";
import { useI18n } from "../i18n/I18nContext";
import { Badge } from "./Badge";
import { statusColor } from "../utils/format";

/**
 * Smart driver picker.
 *
 * The user types a name, plate, chassis, license, or phone. The backend's
 * `/api/drivers?q=...` already searches across all of these (including the
 * driver's linked equipment plate/chassis), so the list updates live.
 *
 * Once a driver is picked, a summary card is shown with their key details
 * (status, contractor, license, equipment count and the first equipment's
 * plate) so the user can verify before logging the violation.
 */
export function DriverPicker({
  value,
  onChange,
  drivers: localDrivers,
}: {
  value?: number;
  onChange: (driverId: number | undefined, driver?: Driver) => void;
  /** Optional pre-loaded driver list (avoids server roundtrip for first matches). */
  drivers?: Driver[];
}) {
  const { t } = useI18n();
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [remote, setRemote] = useState<Driver[]>([]);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<Driver | undefined>();
  const containerRef = useRef<HTMLDivElement>(null);

  // Resolve `value` into a `selected` driver
  useEffect(() => {
    if (!value) {
      setSelected(undefined);
      return;
    }
    if (selected?.id === value) return;
    const fromLocal = localDrivers?.find((d) => d.id === value);
    if (fromLocal) {
      setSelected(fromLocal);
      return;
    }
    let cancelled = false;
    driversApi
      .get(value)
      .then((d) => {
        if (!cancelled) setSelected(d);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  // Local-first quick filter, then server search for plate/chassis/etc.
  const localMatches = useMemo(() => {
    if (!query.trim()) return localDrivers ?? [];
    const q = query.trim().toLowerCase();
    return (localDrivers ?? []).filter((d) => {
      const hay = [
        d.full_name,
        d.full_name_ar || "",
        d.license_number || "",
        d.national_id || "",
        d.phone || "",
        d.contractor_name || "",
        ...(d.equipments || []).map(
          (e) => `${e.equipment_type || ""} ${e.plate_number || ""} ${e.chassis_number || ""}`,
        ),
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [query, localDrivers]);

  // Server search (debounced) - only when local has 0 results OR query may match equipment
  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setRemote([]);
      return;
    }
    setLoading(true);
    const timer = setTimeout(() => {
      driversApi
        .list({ q })
        .then((r) => setRemote(r))
        .catch(() => setRemote([]))
        .finally(() => setLoading(false));
    }, 250);
    return () => clearTimeout(timer);
  }, [query]);

  const merged = useMemo(() => {
    const byId = new Map<number, Driver>();
    for (const d of localMatches) byId.set(d.id, d);
    for (const d of remote) byId.set(d.id, d);
    return Array.from(byId.values()).sort((a, b) =>
      a.full_name.localeCompare(b.full_name),
    );
  }, [localMatches, remote]);

  // Close dropdown on outside click
  useEffect(() => {
    function onDoc(e: MouseEvent) {
      if (!containerRef.current?.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, []);

  function pick(d: Driver) {
    setSelected(d);
    onChange(d.id, d);
    setQuery("");
    setOpen(false);
  }
  function clear() {
    setSelected(undefined);
    onChange(undefined, undefined);
    setQuery("");
    setOpen(true);
  }

  return (
    <div className="md:col-span-2 space-y-2" ref={containerRef}>
      <label className="block text-sm font-medium text-slate-300">
        {t("find_driver")} <span className="text-red-400">*</span>
      </label>

      {selected ? (
        <div className="rounded-lg border border-indigo-500/40 bg-indigo-500/5 p-3">
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-start gap-3">
              <div className="rounded-full bg-indigo-500/20 p-2">
                <User2 size={18} className="text-indigo-300" />
              </div>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-slate-50">{selected.full_name}</span>
                  <Badge className={(statusColor[selected.status] || "bg-slate-800 text-slate-200") + " ring-1"}>
                    {t((`status_${selected.status}`) as any)}
                  </Badge>
                  {selected.is_blacklisted && (
                    <Badge className="bg-red-500/10 text-red-300 ring-1 ring-red-500/40">{t("blacklisted")}</Badge>
                  )}
                </div>
                <div className="mt-1 grid gap-x-4 gap-y-0.5 text-xs text-slate-300 sm:grid-cols-2">
                  <div>{t("contractor")}: <span className="text-slate-100">{selected.contractor_name || "-"}</span></div>
                  <div>{t("license_number")}: <span className="text-slate-100">{selected.license_number || "-"}</span></div>
                  <div>{t("nationality")}: <span className="text-slate-100">{selected.nationality || "-"}</span></div>
                  <div>{t("phone")}: <span className="text-slate-100">{selected.phone || "-"}</span></div>
                  <div>{t("driver_violations")}: <span className="text-slate-100">{selected.violation_count ?? 0}</span></div>
                  <div>{t("driver_equipment_count")}: <span className="text-slate-100">{selected.equipments?.length ?? 0}</span></div>
                </div>
                {selected.equipments && selected.equipments.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {selected.equipments.slice(0, 4).map((e) => (
                      <span
                        key={e.id}
                        className="rounded-md bg-slate-800/80 px-2 py-0.5 text-xs text-slate-200 ring-1 ring-slate-700"
                      >
                        {e.equipment_type}
                        {e.plate_number ? ` · ${e.plate_number}` : ""}
                      </span>
                    ))}
                    {selected.equipments.length > 4 && (
                      <span className="rounded-md bg-slate-800/60 px-2 py-0.5 text-xs text-slate-400">
                        +{selected.equipments.length - 4} {t("more")}
                      </span>
                    )}
                  </div>
                )}
              </div>
            </div>
            <button
              onClick={clear}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800"
              type="button"
            >
              <Pencil size={12} /> {t("change_driver")}
            </button>
          </div>
        </div>
      ) : (
        <div className="relative">
          <div className="relative">
            <Search size={16} className="absolute start-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input
              autoFocus
              type="text"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setOpen(true);
              }}
              onFocus={() => setOpen(true)}
              placeholder={t("find_driver_placeholder")}
              className="w-full rounded-lg border border-slate-700 bg-slate-900/60 ps-9 pe-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500"
            />
          </div>
          {open && (
            <div className="absolute z-20 mt-1 w-full overflow-hidden rounded-lg border border-slate-700 bg-slate-900 shadow-2xl">
              <div className="max-h-72 overflow-y-auto">
                {loading && (
                  <div className="px-3 py-2 text-xs text-slate-400">{t("loading")}</div>
                )}
                {!loading && merged.length === 0 && (
                  <div className="px-3 py-4 text-center text-xs text-slate-400">
                    {query ? t("no_matching_drivers") : t("find_driver_placeholder")}
                  </div>
                )}
                {merged.slice(0, 50).map((d) => {
                  const firstEq = d.equipments?.[0];
                  return (
                    <button
                      key={d.id}
                      type="button"
                      onClick={() => pick(d)}
                      className="flex w-full items-center justify-between gap-3 px-3 py-2 text-start text-sm hover:bg-slate-800"
                    >
                      <div>
                        <div className="font-medium text-slate-100">{d.full_name}</div>
                        <div className="text-xs text-slate-400">
                          {d.contractor_name ? `${d.contractor_name} · ` : ""}
                          {d.license_number || "-"}
                          {firstEq ? ` · ${firstEq.equipment_type}${firstEq.plate_number ? " (" + firstEq.plate_number + ")" : ""}` : ""}
                        </div>
                      </div>
                      <Badge className={(statusColor[d.status] || "bg-slate-800 text-slate-200") + " ring-1"}>
                        {t((`status_${d.status}`) as any)}
                      </Badge>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
          <p className="mt-1 text-xs text-slate-500">{t("plate_search_hint")}</p>
        </div>
      )}
    </div>
  );
}
