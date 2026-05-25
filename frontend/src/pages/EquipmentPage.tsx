import { useEffect, useMemo, useRef, useState } from "react";
import { Plus, Search, Pencil, Trash2, FileText, RefreshCw, Upload, Truck, Trash } from "lucide-react";
import { contractorsApi, driversApi, equipmentApi } from "../api/endpoints";
import type { Contractor, Driver, Equipment } from "../types";
import { Button } from "../components/Button";
import { Input, Select } from "../components/Input";
import { Modal } from "../components/Modal";
import { Table, type Column } from "../components/Table";
import { Badge } from "../components/Badge";
import { Card } from "../components/Card";
import { useI18n } from "../i18n/I18nContext";
import { useAuth } from "../context/AuthContext";
import { useToast } from "../components/Toast";
import { apiDownloadUrl } from "../api/client";
import { toInputDateTime, fromInputDateTime } from "../utils/format";

type FormState = Partial<Equipment> & { equipment_type: string };
const emptyForm: FormState = {
  equipment_type: "",
  chassis_number: "",
  plate_number: "",
  ownership: "",
  condition: "",
  last_inspection_date: null,
  ivms_installed: null,
  emergency_kit: null,
  project: "",
  submission_date: null,
  notes: "",
  is_active: true,
  driver_id: null,
  contractor_id: null,
};

function conditionColor(c: string | null | undefined): string {
  const v = (c || "").toLowerCase();
  if (v === "excellent") return "bg-emerald-500/15 text-emerald-300 ring-emerald-500/30 ring-1";
  if (v === "good") return "bg-sky-500/15 text-sky-300 ring-sky-500/30 ring-1";
  if (v === "fair") return "bg-amber-500/15 text-amber-300 ring-amber-500/30 ring-1";
  return "bg-slate-700/30 text-slate-300 ring-slate-600/40 ring-1";
}

export function EquipmentPage() {
  const { t } = useI18n();
  const { user } = useAuth();
  const { show } = useToast();

  const [rows, setRows] = useState<Equipment[]>([]);
  const [drivers, setDrivers] = useState<Driver[]>([]);
  const [contractors, setContractors] = useState<Contractor[]>([]);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState("");
  const [contractorFilter, setContractorFilter] = useState<number | "">("");
  const [conditionFilter, setConditionFilter] = useState<string>("");
  const [ownershipFilter, setOwnershipFilter] = useState<string>("");

  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Equipment | null>(null);
  const [form, setForm] = useState<FormState>(emptyForm);
  const [submitting, setSubmitting] = useState(false);

  const canEdit = user?.role === "admin" || user?.role === "data_entry";
  const isAdmin = user?.role === "admin";

  const fileRef = useRef<HTMLInputElement | null>(null);
  const [importing, setImporting] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [bulkDeleting, setBulkDeleting] = useState(false);

  function toggleOne(e: Equipment) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(e.id)) next.delete(e.id);
      else next.add(e.id);
      return next;
    });
  }
  function toggleAll(visible: Equipment[]) {
    setSelected((prev) => {
      const allHere = visible.every((e) => prev.has(e.id));
      const next = new Set(prev);
      if (allHere) {
        for (const e of visible) next.delete(e.id);
      } else {
        for (const e of visible) next.add(e.id);
      }
      return next;
    });
  }
  async function deleteSelected() {
    const ids = Array.from(selected);
    if (ids.length === 0) return;
    if (!confirm(t("delete_selected_confirm").replace("{n}", String(ids.length)))) return;
    setBulkDeleting(true);
    try {
      const r = await equipmentApi.bulkDelete(ids);
      show("success", t("bulk_delete_done").replace("{n}", String(r.deleted)));
      setSelected(new Set());
      await refresh();
    } catch (e: any) {
      show("error", e?.response?.data?.detail || "Bulk delete failed");
    } finally {
      setBulkDeleting(false);
    }
  }
  async function deleteAllFiltered() {
    if (rows.length === 0) return;
    if (!confirm(t("delete_all_filtered_confirm").replace("{n}", String(rows.length)))) return;
    setBulkDeleting(true);
    try {
      const r = await equipmentApi.bulkDelete(rows.map((x) => x.id));
      show("success", t("bulk_delete_done").replace("{n}", String(r.deleted)));
      setSelected(new Set());
      await refresh();
    } catch (e: any) {
      show("error", e?.response?.data?.detail || "Bulk delete failed");
    } finally {
      setBulkDeleting(false);
    }
  }

  async function onFileChosen(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (!f) return;
    setImporting(true);
    try {
      const r = await equipmentApi.importExcel(f);
      const errCount = r.errors?.length || 0;
      const skipCount = r.skipped?.length || 0;
      const summary = t("equipment_import_summary")
        .replace("{eq}", String(r.created_equipment))
        .replace("{drv}", String(r.created_drivers))
        .replace("{ctr}", String(r.created_contractors))
        .replace("{sk}", String(skipCount))
        .replace("{er}", String(errCount));
      if (errCount > 0) {
        const firstErr = r.errors[0];
        show("warning", `${summary} First error (row ${firstErr.row}): ${firstErr.error}`);
      } else if (skipCount > 0) {
        show("info", summary);
      } else {
        show("success", summary);
      }
      await refresh();
    } catch (err: any) {
      show("error", err?.response?.data?.detail || "Import failed");
    } finally {
      setImporting(false);
    }
  }

  async function refresh() {
    setLoading(true);
    try {
      const [e, d, c] = await Promise.all([
        equipmentApi.list({
          q: q || undefined,
          contractor_id: contractorFilter === "" ? undefined : contractorFilter,
          condition: conditionFilter || undefined,
          ownership: ownershipFilter || undefined,
        }),
        driversApi.list({ include_inactive: true }),
        contractorsApi.list({ include_inactive: true }),
      ]);
      setRows(e);
      setDrivers(d);
      setContractors(c);
    } catch (e: any) {
      show("error", e?.response?.data?.detail || "Failed to load");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void refresh(); /* eslint-disable-next-line */ }, []);

  function openCreate() {
    setEditing(null);
    setForm(emptyForm);
    setModalOpen(true);
  }
  function openEdit(e: Equipment) {
    setEditing(e);
    setForm({
      ...e,
      last_inspection_date: e.last_inspection_date ?? null,
      submission_date: e.submission_date ?? null,
    });
    setModalOpen(true);
  }

  async function submit() {
    setSubmitting(true);
    try {
      const payload = {
        ...form,
        last_inspection_date: form.last_inspection_date
          ? fromInputDateTime(form.last_inspection_date as string)
          : null,
        submission_date: form.submission_date
          ? fromInputDateTime(form.submission_date as string)
          : null,
        driver_id: form.driver_id || null,
        contractor_id: form.contractor_id || null,
      };
      if (editing) {
        await equipmentApi.update(editing.id, payload);
        show("success", "Equipment updated");
      } else {
        await equipmentApi.create(payload);
        show("success", "Equipment added");
      }
      setModalOpen(false);
      await refresh();
    } catch (e: any) {
      show("error", e?.response?.data?.detail || "Save failed");
    } finally {
      setSubmitting(false);
    }
  }

  async function remove(e: Equipment) {
    if (!confirm(t("delete_confirm"))) return;
    try {
      await equipmentApi.remove(e.id);
      show("success", "Equipment deleted");
      await refresh();
    } catch (err: any) {
      show("error", err?.response?.data?.detail || "Delete failed");
    }
  }

  const cols: Column<Equipment>[] = useMemo(() => [
    {
      key: "type", header: t("equipment_type"),
      cell: (e) => (
        <div className="flex items-center gap-2">
          <Truck size={14} className="text-slate-500 shrink-0" />
          <div>
            <div className="font-medium text-slate-100">{e.equipment_type}</div>
            {e.project && <div className="text-[11px] text-slate-400">{e.project}</div>}
          </div>
        </div>
      ),
    },
    { key: "plate", header: t("plate_number"), cell: (e) => e.plate_number || "-" },
    { key: "chassis", header: t("chassis_number"), cell: (e) => (
      <span className="font-mono text-xs">{e.chassis_number || "-"}</span>
    )},
    {
      key: "driver", header: t("driver"),
      cell: (e) => e.driver_name || <span className="text-slate-500">{t("no_driver")}</span>,
    },
    {
      key: "contractor", header: t("contractor"),
      cell: (e) => e.contractor_name || <span className="text-slate-500">{t("no_contractor")}</span>,
    },
    { key: "ownership", header: t("ownership"), cell: (e) => e.ownership || "-" },
    {
      key: "condition", header: t("condition"),
      cell: (e) => e.condition
        ? <Badge className={conditionColor(e.condition)}>{e.condition}</Badge>
        : <span className="text-slate-500">-</span>,
    },
    {
      key: "ivms", header: t("ivms_installed"),
      cell: (e) => e.ivms_installed === null || e.ivms_installed === undefined
        ? <span className="text-slate-500">-</span>
        : (e.ivms_installed ? <Badge className="bg-emerald-500/15 text-emerald-300 ring-emerald-500/30 ring-1">{t("yes")}</Badge>
                            : <Badge className="bg-red-500/15 text-red-300 ring-red-500/30 ring-1">{t("no")}</Badge>),
    },
    {
      key: "kit", header: t("emergency_kit"),
      cell: (e) => e.emergency_kit === null || e.emergency_kit === undefined
        ? <span className="text-slate-500">-</span>
        : (e.emergency_kit ? <Badge className="bg-emerald-500/15 text-emerald-300 ring-emerald-500/30 ring-1">{t("yes")}</Badge>
                            : <Badge className="bg-red-500/15 text-red-300 ring-red-500/30 ring-1">{t("no")}</Badge>),
    },
    {
      key: "actions", header: t("actions"),
      cell: (e) => (
        <div className="flex items-center gap-1.5">
          {canEdit && (
            <button onClick={() => openEdit(e)} title={t("edit")} className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-sky-300">
              <Pencil size={16} />
            </button>
          )}
          {isAdmin && (
            <button onClick={() => remove(e)} title={t("delete")} className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-red-300">
              <Trash2 size={16} />
            </button>
          )}
        </div>
      ),
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
  ], [t, canEdit, isAdmin]);

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h1 className="text-2xl font-bold text-slate-50">{t("equipment")}</h1>
          <p className="text-sm text-slate-400">{rows.length} {t("total").toLowerCase()}</p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          {canEdit && (
            <>
              <a
                href={apiDownloadUrl("/api/equipment/import-template.xlsx")}
                target="_blank" rel="noreferrer"
                title={t("download_template")}
                className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-800/60 px-3 py-2 text-xs text-slate-100 hover:bg-slate-800"
              >
                <FileText size={14} /> {t("download_template")}
              </a>
              <input ref={fileRef} type="file" accept=".xlsx" className="hidden" onChange={onFileChosen} />
              <Button variant="secondary" icon={<Upload size={14} />} loading={importing} onClick={() => fileRef.current?.click()} title={t("accept_original_excel")}>
                {t("import_excel")}
              </Button>
            </>
          )}
          {canEdit && (
            <Button icon={<Plus size={16} />} onClick={openCreate}>{t("add_equipment")}</Button>
          )}
        </div>
      </div>

      {canEdit && (
        <div className="rounded-md border border-indigo-500/20 bg-indigo-500/5 px-3 py-2 text-xs text-indigo-200">
          {t("accept_original_excel")} <span className="mx-1 text-slate-500">|</span> {t("import_safe_note")}
        </div>
      )}

      <Card>
        <div className="grid gap-3 md:grid-cols-5">
          <Input placeholder={t("search")} value={q} onChange={(e) => setQ(e.target.value)} leftIcon={<Search size={14} />} />
          <Select value={contractorFilter} onChange={(e) => setContractorFilter(e.target.value === "" ? "" : Number(e.target.value))}>
            <option value="">{t("filter_by_contractor")}</option>
            {contractors.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </Select>
          <Select value={conditionFilter} onChange={(e) => setConditionFilter(e.target.value)}>
            <option value="">{t("filter_by_condition")}</option>
            <option value="Excellent">{t("cond_excellent")}</option>
            <option value="Good">{t("cond_good")}</option>
            <option value="Fair">{t("cond_fair")}</option>
          </Select>
          <Select value={ownershipFilter} onChange={(e) => setOwnershipFilter(e.target.value)}>
            <option value="">{t("filter_by_ownership")}</option>
            <option value="Company">{t("own_company")}</option>
            <option value="Private">{t("own_private")}</option>
          </Select>
          <div className="flex gap-2">
            <Button variant="secondary" icon={<RefreshCw size={14} />} onClick={refresh}>{t("apply")}</Button>
            <Button variant="ghost" onClick={() => { setQ(""); setContractorFilter(""); setConditionFilter(""); setOwnershipFilter(""); setTimeout(refresh, 0); }}>{t("reset_filters")}</Button>
          </div>
        </div>
      </Card>

      {isAdmin && (selected.size > 0 || rows.length > 0) && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border border-slate-800 bg-slate-900/40 px-3 py-2 text-xs">
          <span className="text-slate-300">
            {selected.size > 0
              ? t("selected_count").replace("{n}", String(selected.size))
              : t("import_safe_note")}
          </span>
          {selected.size > 0 && (
            <>
              <Button size="sm" variant="danger" icon={<Trash size={12} />} loading={bulkDeleting} onClick={deleteSelected}>
                {t("delete_selected")} ({selected.size})
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>{t("cancel")}</Button>
            </>
          )}
          {selected.size === 0 && rows.length > 0 && (
            <Button size="sm" variant="ghost" icon={<Trash size={12} />} loading={bulkDeleting} onClick={deleteAllFiltered}>
              {t("delete_all_filtered")} ({rows.length})
            </Button>
          )}
        </div>
      )}

      <Table
        columns={cols}
        rows={rows}
        loading={loading}
        empty={t("no_data")}
        selection={isAdmin ? { selectedIds: selected, onToggle: toggleOne, onToggleAll: toggleAll } : undefined}
      />

      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editing ? t("edit_equipment") : t("add_equipment")}
        size="lg"
        footer={
          <>
            <Button variant="secondary" onClick={() => setModalOpen(false)}>{t("cancel")}</Button>
            <Button onClick={submit} loading={submitting}>{t("save")}</Button>
          </>
        }
      >
        <div className="grid gap-3 md:grid-cols-2">
          <Input label={t("equipment_type")} value={form.equipment_type} onChange={(e) => setForm({ ...form, equipment_type: e.target.value })} />
          <Input label={t("plate_number")} value={form.plate_number || ""} onChange={(e) => setForm({ ...form, plate_number: e.target.value })} />
          <Input label={t("chassis_number")} value={form.chassis_number || ""} onChange={(e) => setForm({ ...form, chassis_number: e.target.value })} />
          <Input label={t("project")} value={form.project || ""} onChange={(e) => setForm({ ...form, project: e.target.value })} />
          <Select label={t("ownership")} value={form.ownership || ""} onChange={(e) => setForm({ ...form, ownership: e.target.value })}>
            <option value="">{t("select_ownership")}</option>
            <option value="Company">{t("own_company")}</option>
            <option value="Private">{t("own_private")}</option>
          </Select>
          <Select label={t("condition")} value={form.condition || ""} onChange={(e) => setForm({ ...form, condition: e.target.value })}>
            <option value="">{t("select_condition")}</option>
            <option value="Excellent">{t("cond_excellent")}</option>
            <option value="Good">{t("cond_good")}</option>
            <option value="Fair">{t("cond_fair")}</option>
          </Select>
          <Input type="datetime-local" label={t("last_inspection_date")} value={toInputDateTime(form.last_inspection_date as string | null)} onChange={(e) => setForm({ ...form, last_inspection_date: e.target.value })} />
          <Input type="datetime-local" label={t("submission_date")} value={toInputDateTime(form.submission_date as string | null)} onChange={(e) => setForm({ ...form, submission_date: e.target.value })} />
          <Select label={t("ivms_installed")} value={form.ivms_installed === null || form.ivms_installed === undefined ? "" : form.ivms_installed ? "yes" : "no"} onChange={(e) => setForm({ ...form, ivms_installed: e.target.value === "" ? null : e.target.value === "yes" })}>
            <option value="">-</option>
            <option value="yes">{t("yes")}</option>
            <option value="no">{t("no")}</option>
          </Select>
          <Select label={t("emergency_kit")} value={form.emergency_kit === null || form.emergency_kit === undefined ? "" : form.emergency_kit ? "yes" : "no"} onChange={(e) => setForm({ ...form, emergency_kit: e.target.value === "" ? null : e.target.value === "yes" })}>
            <option value="">-</option>
            <option value="yes">{t("yes")}</option>
            <option value="no">{t("no")}</option>
          </Select>
          <Select label={t("driver")} value={form.driver_id ?? ""} onChange={(e) => setForm({ ...form, driver_id: e.target.value === "" ? null : Number(e.target.value) })}>
            <option value="">{t("no_driver")}</option>
            {drivers.map((d) => <option key={d.id} value={d.id}>{d.full_name}{d.license_number ? ` (${d.license_number})` : ""}</option>)}
          </Select>
          <Select label={t("contractor")} value={form.contractor_id ?? ""} onChange={(e) => setForm({ ...form, contractor_id: e.target.value === "" ? null : Number(e.target.value) })}>
            <option value="">{t("no_contractor")}</option>
            {contractors.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </Select>
          <div className="md:col-span-2">
            <Input label={t("notes")} value={form.notes || ""} onChange={(e) => setForm({ ...form, notes: e.target.value })} />
          </div>
        </div>
      </Modal>
    </div>
  );
}
