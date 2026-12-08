"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { ApiError, api, getAccess } from "@/lib/api";
import Sidebar from "@/components/Sidebar";

type Child = { id: string; name: string; grade_level?: string | null };
type SchedEntry = { weekday: number; start_time: string; end_time: string; subject: string; kind?: string };
type Activity = {
  id: string; title: string; weekday?: number | null; start_time: string; end_time: string;
  recurrence: string; travel_before_min: number; travel_after_min: number; is_blocking: boolean;
};

type YearCounts = { schedules: number; activities: number; homeworks: number; images: number; notifications: number };
type YearInfo = {
  school_year: number;
  grade_level?: string | null;
  school_name?: string | null;
  counts: YearCounts;
  years_with_homeworks: number[];
};

const DAYS = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"];

export default function CriancasPage() {
  const router = useRouter();
  const [children, setChildren] = useState<Child[]>([]);
  const [childId, setChildId] = useState("");
  const [newName, setNewName] = useState("");
  const [newGrade, setNewGrade] = useState("");
  const [tab, setTab] = useState<"grade" | "atividades">("grade");
  const [schedules, setSchedules] = useState<SchedEntry[]>([]);
  const [activities, setActivities] = useState<Activity[]>([]);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // RF-26.12: ano letivo / rollover (fluxo em 2 etapas)
  const [yearInfo, setYearInfo] = useState<YearInfo | null>(null);
  const [yearBusy, setYearBusy] = useState(false);
  const [showYearPanel, setShowYearPanel] = useState(false);
  const [yNewYear, setYNewYear] = useState(() => new Date().getFullYear() + 1);
  const [yNewGrade, setYNewGrade] = useState("");
  const [yNewSchool, setYNewSchool] = useState("");
  const [yConfirm, setYConfirm] = useState("");
  const yearPanelRef = useRef<HTMLDivElement>(null);
  const importRef = useRef<HTMLDivElement>(null);

  // form grade
  const [gDay, setGDay] = useState(0);
  const [gStart, setGStart] = useState("07:30");
  const [gEnd, setGEnd] = useState("08:20");
  const [gSubject, setGSubject] = useState("Matemática");
  // form atividade
  const [aTitle, setATitle] = useState("Natação");
  const [aDay, setADay] = useState(2);
  const [aStart, setAStart] = useState("17:00");
  const [aEnd, setAEnd] = useState("18:00");
  const [aTravel, setATravel] = useState(20);
  const [aBlocking, setABlocking] = useState(true);

  useEffect(() => {
    if (!getAccess()) router.push("/login");
  }, [router]);

  const loadChildren = useCallback(async () => {
    const kids = await api<{ items: Child[] }>("/children");
    setChildren(kids.items);
    if (!childId && kids.items.length > 0) setChildId(kids.items[0].id);
  }, [childId]);

  const loadAgenda = useCallback(async (cid: string) => {
    if (!cid) return;
    const ag = await api<{ schedules: SchedEntry[]; activities: Activity[] }>(`/children/${cid}/agenda`);
    setSchedules(ag.schedules.map((s) => ({ ...s })));
    setActivities(ag.activities);
  }, []);

  const loadYear = useCallback(async (cid: string) => {
    if (!cid) return;
    setYearBusy(true);
    try {
      const info = await api<YearInfo>(`/children/${cid}/school-year`);
      setYearInfo(info);
      setYNewYear(info.school_year + 1);
    } catch {
      setYearInfo(null);
    } finally {
      setYearBusy(false);
    }
  }, []);

  useEffect(() => {
    if (!getAccess()) return;
    loadChildren().catch(() => router.push("/login"));
  }, [loadChildren, router]);

  useEffect(() => {
    if (childId) {
      setYearInfo(null);
      setShowYearPanel(false);
      setYConfirm("");
      loadAgenda(childId).catch((e) => setMsg(e instanceof Error ? e.message : "Falha."));
      loadYear(childId);
      loadAccess(childId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [childId, loadAgenda, loadYear]);

  async function loadAccess(cid: string) {
    setShownCode(null);
    try {
      const m = await api<{ active: boolean; revoked: boolean; last_login_at?: string | null }>(
        `/children/${cid}/access-code`
      );
      setAccessMeta(m);
    } catch {
      setAccessMeta(null);
    }
  }

  // RF-26.12: foco no painel ao abrir (a11y)
  useEffect(() => {
    if (showYearPanel) yearPanelRef.current?.focus();
  }, [showYearPanel]);

  function openYearPanel() {
    setMsg(null);
    setShowYearPanel(true);
  }

  async function rolloverYear(e: React.FormEvent) {
    e.preventDefault();
    if (!childId || !yearInfo) return;
    if (busy || yearBusy) return;
    if (yConfirm !== `INICIAR ${yNewYear}`) return;
    setBusy(true);
    setMsg(null);
    try {
      await api(`/children/${childId}/school-year/rollover`, {
        method: "POST",
        body: JSON.stringify({
          from_year: yearInfo.school_year,
          school_year: yNewYear,
          grade_level: yNewGrade || null,
          school_name: yNewSchool || null,
          confirm: yConfirm,
        }),
      });
      setMsg(`Ano letivo ${yNewYear} iniciado! Importe a nova rotina abaixo. ✨`);
      setYConfirm("");
      setShowYearPanel(false);
      await loadAgenda(childId);
      await loadYear(childId);
      importRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setMsg("Os dados mudaram (outra aba atualizou o ano). Recarregue.");
      } else {
        setMsg(err instanceof Error ? err.message : "Falha ao iniciar novo ano.");
      }
    } finally {
      setBusy(false);
    }
  }

  async function genCode() {
    if (!childId) return;
    setAccessBusy(true);
    setMsg(null);
    try {
      const body = await api<{ code: string }>(`/children/${childId}/access-code`, { method: "POST", body: "{}" });
      await loadAccess(childId); // atualiza status; limpa código antigo (o novo é exibido abaixo)
      setShownCode(body.code);
      setMsg("Código gerado! Anote agora — ele não será exibido de novo. 🔑");
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Falha ao gerar código.");
    } finally {
      setAccessBusy(false);
    }
  }

  async function revokeCode() {
    if (!childId || !window.confirm("Revogar o acesso da criança? Ela sairá na hora.")) return;
    setAccessBusy(true);
    try {
      await api(`/children/${childId}/access-code`, { method: "DELETE" });
      setShownCode(null);
      await loadAccess(childId);
      setMsg("Acesso da criança revogado.");
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Falha ao revogar.");
    } finally {
      setAccessBusy(false);
    }
  }

  async function copyCode() {
    if (!shownCode) return;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(shownCode);
      } else {
        // fallback p/ HTTP sem secure context (clipboard API indisponível)
        const ta = document.createElement("textarea");
        ta.value = shownCode;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        const ok = document.execCommand("copy");
        document.body.removeChild(ta);
        if (!ok) throw new Error("copy failed");
      }
      setMsg("Código copiado! 📋");
    } catch {
      setMsg("Não consegui copiar — anote o código da tela.");
    }
  }

  async function addChild(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      const c = await api<Child>("/children", { method: "POST", body: JSON.stringify({ name: newName, grade_level: newGrade || null }) });
      setNewName("");
      setNewGrade("");
      await loadChildren();
      setChildId(c.id);
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Falha.");
    } finally {
      setBusy(false);
    }
  }

  function addScheduleRow() {
    if (gEnd <= gStart) {
      setMsg("Fim deve ser depois do início.");
      return;
    }
    setSchedules([...schedules, { weekday: gDay, start_time: gStart, end_time: gEnd, subject: gSubject }]);
  }

  async function saveSchedules() {
    if (!window.confirm("Salvar substitui a grade inteira. Continuar?")) return;
    setBusy(true);
    setMsg(null);
    try {
      await api(`/children/${childId}/schedules`, {
        method: "POST",
        body: JSON.stringify({ replace: true, entries: schedules }),
      });
      setMsg("Grade salva! ✅");
      await loadAgenda(childId);
    } catch (err) {
      if (err instanceof ApiError && err.code === "SCHEDULE_OVERLAP") {
        setMsg("A IA trouxe horários sobrepostos com a grade atual. Marque “Substituir atual” ou ajuste manualmente.");
      } else {
        setMsg(err instanceof Error ? err.message : "Falha ao importar.");
      }
    } finally {
      setBusy(false);
    }
  }

  async function deleteActivity(id: string, title: string) {
    if (!window.confirm(`Excluir "${title}"? O motor deixará de respeitar esse horário.`)) return;
    setBusy(true);
    try {
      await api(`/children/${childId}/activities/${id}`, { method: "DELETE" });
      setMsg("Atividade excluída.");
      await loadAgenda(childId);
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Falha ao excluir.");
    } finally {
      setBusy(false);
    }
  }

  async function addActivity(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    try {
      await api(`/children/${childId}/activities`, {
        method: "POST",
        body: JSON.stringify({
          title: aTitle, weekday: aDay, start_time: aStart, end_time: aEnd,
          recurrence: "weekly", travel_before_min: aTravel, travel_after_min: 0, is_blocking: aBlocking,
        }),
      });
      setMsg("Atividade salva! ✅");
      await loadAgenda(childId);
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Falha.");
    } finally {
      setBusy(false);
    }
  }

  // RF-25: acesso da criança por código
  const [accessMeta, setAccessMeta] = useState<{
    active: boolean; revoked: boolean; last_login_at?: string | null;
  } | null>(null);
  const [shownCode, setShownCode] = useState<string | null>(null);
  const [accessBusy, setAccessBusy] = useState(false);

  // importação por inferência (texto/foto)
  const [impText, setImpText] = useState("");
  const [impFile, setImpFile] = useState<File | null>(null);
  const [impReplace, setImpReplace] = useState(false);

  async function importRoutine(e: React.FormEvent) {
    e.preventDefault();
    if (!childId || (!impText.trim() && !impFile)) {
      setMsg("Cole o texto da rotina ou anexe a foto da grade.");
      return;
    }
    setBusy(true);
    setMsg(null);
    try {
      const build = () => {
        const form = new FormData();
        if (impText.trim()) form.append("text", impText.trim());
        if (impFile) form.append("file", impFile);
        form.append("replace", String(impReplace));
        return form;
      };
      let r;
      try {
        r = await api<{
          schedules_created: number; activities_created: number; availability_saved: number;
          needs_review: boolean; warnings: string[];
        }>(`/children/${childId}/routine/import`, { method: "POST", body: build() });
      } catch (err) {
        // provider intermitente → 1 retentativa automática antes de pedir ação
        if (err instanceof ApiError && err.retryable) {
          setMsg("A IA hesitou — tentando de novo automaticamente… 🔄");
          await new Promise((res) => setTimeout(res, 3000));
          r = await api<{
            schedules_created: number; activities_created: number; availability_saved: number;
            needs_review: boolean; warnings: string[];
          }>(`/children/${childId}/routine/import`, { method: "POST", body: build() });
        } else {
          throw err;
        }
      }
      setImpText("");
      setImpFile(null);
      await loadAgenda(childId);
      setMsg(`Rotina importada: ${r.schedules_created} aulas, ${r.activities_created} atividades, ${r.availability_saved} janelas do responsável.` +
        (r.needs_review ? " Confira os dados. 🔍" : " ✅") +
        (r.warnings.length > 0 ? ` (${r.warnings.length} trechos ignorados)` : ""));
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Falha ao importar.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="layout">
      <Sidebar active="/criancas" />
      <main className="main">
        <div className="topbar">
          <h1>Crianças</h1>
          <select aria-label="Criança" value={childId} onChange={(e) => setChildId(e.target.value)}>
            {children.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
          </select>
          <div className="spacer" />
          <form onSubmit={addChild} style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <input type="text" placeholder="Nome" aria-label="Nome da criança" value={newName} onChange={(e) => setNewName(e.target.value)} required style={{ flex: "1 1 120px", minWidth: 0 }} />
            <input type="text" placeholder="Série (ex. 5º ano)" aria-label="Série" value={newGrade} onChange={(e) => setNewGrade(e.target.value)} style={{ flex: "1 1 120px", minWidth: 0 }} />
            <button className="btn-primary" disabled={busy}>+ Adicionar</button>
          </form>
        </div>
        {msg && <p className="muted" role="status">{msg}</p>}

        {childId && (
          <div className="card" style={{ marginBottom: 16 }} aria-label="Ano letivo">
            <h2>Ano letivo 🎓</h2>
            {yearBusy && !yearInfo ? (
              <p className="muted">Carregando ano letivo…</p>
            ) : yearInfo ? (
              <p className="muted">
                Ano letivo {yearInfo.school_year}
                {yearInfo.grade_level ? ` · ${yearInfo.grade_level}` : ""}
                {yearInfo.school_name ? ` · ${yearInfo.school_name}` : ""}
              </p>
            ) : (
              <p className="muted">Não foi possível carregar o ano letivo.</p>
            )}
            {!showYearPanel && (
              <button type="button" className="btn-secondary" disabled={yearBusy || !yearInfo} onClick={openYearPanel}>
                Iniciar novo ano letivo
              </button>
            )}
            {showYearPanel && yearInfo && (
              <div ref={yearPanelRef} tabIndex={-1} aria-label="Iniciar novo ano letivo" style={{ marginTop: 12, borderTop: "1px solid #eef2f7", paddingTop: 12 }}>
                <h3 style={{ margin: "0 0 8px" }}>Revisão do ano {yearInfo.school_year}</h3>
                <p aria-live="polite">
                  {yearInfo.counts.schedules} aulas, {yearInfo.counts.activities} atividades extras,{" "}
                  {yearInfo.counts.homeworks} tarefas e {yearInfo.counts.images} fotos serão excluídas DEFINITIVAMENTE.
                </p>
                <p className="muted">
                  Atenção: não há como desfazer. A disponibilidade do responsável e o código da criança serão mantidos.
                </p>
                <form onSubmit={rolloverYear}>
                  <label htmlFor="y-new-year">Novo ano</label>
                  <input
                    id="y-new-year" type="number" value={yNewYear}
                    onChange={(e) => setYNewYear(Number(e.target.value) || 0)}
                    style={{ width: "100%" }} required
                  />
                  <label htmlFor="y-new-grade">Nova série</label>
                  <input
                    id="y-new-grade" type="text" value={yNewGrade}
                    onChange={(e) => setYNewGrade(e.target.value)}
                    placeholder="Ex.: 8º ano" style={{ width: "100%" }}
                  />
                  <label htmlFor="y-new-school">Nova escola</label>
                  <input
                    id="y-new-school" type="text" value={yNewSchool}
                    onChange={(e) => setYNewSchool(e.target.value)}
                    placeholder="Ex.: Escola Y" style={{ width: "100%" }}
                  />
                  <label htmlFor="y-confirm">Digite INICIAR {yNewYear} para confirmar</label>
                  <input
                    id="y-confirm" type="text" value={yConfirm}
                    onChange={(e) => setYConfirm(e.target.value)}
                    autoComplete="off" style={{ width: "100%" }}
                  />
                  <div style={{ display: "flex", gap: 8, marginTop: 12, flexWrap: "wrap" }}>
                    <button
                      className="btn-primary"
                      disabled={busy || yearBusy || yConfirm !== `INICIAR ${yNewYear}`}
                    >
                      Encerrar {yearInfo.school_year} e iniciar {yNewYear}
                    </button>
                    <button type="button" className="btn-secondary" onClick={() => setShowYearPanel(false)}>
                      Cancelar
                    </button>
                  </div>
                </form>
              </div>
            )}
          </div>
        )}

        {childId && (
          <div ref={importRef} id="import-card" className="card" style={{ marginBottom: 16, borderLeft: "4px solid var(--tertiary)" }} aria-label="Importar rotina">
            <h2>Importar rotina por foto ou texto ✨</h2>
            <p className="muted">Cole a grade/horários ou fotografe o bilhete — a IA preenche aulas, atividades e seus horários livres.</p>
            <form onSubmit={importRoutine}>
              <textarea
                rows={3} value={impText} onChange={(e) => setImpText(e.target.value)}
                placeholder={"Ex.: Aula seg a sex 07:30-12:00. Natação qua 17h-18h. Trabalho seg/qua/sex de manhã; outra semana ter/qui/sab. Hoje de folga."}
                aria-label="Texto da rotina" style={{ width: "100%" }}
              />
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 8, alignItems: "center" }}>
                <input type="file" accept="image/jpeg,image/png,image/webp" aria-label="Foto da rotina"
                  onChange={(e) => setImpFile(e.target.files?.[0] || null)} />
                <label style={{ display: "flex", gap: 6, alignItems: "center", fontSize: 13 }}>
                  <input type="checkbox" checked={impReplace} onChange={(e) => setImpReplace(e.target.checked)} style={{ minHeight: 24, width: 24 }} />
                  Substituir atual
                </label>
                <button className="btn-primary" disabled={busy || (!impText.trim() && !impFile)}>Importar rotina</button>
              </div>
            </form>
          </div>
        )}

        {!childId && <div className="empty">Cadastre uma criança para montar a rotina.</div>}

        {childId && (
          <div className="card child-code" style={{ marginBottom: 16 }} aria-label="Acesso da criança">
            <h2>Acesso da criança 🔑</h2>
            <p className="muted">
              Gere um código para a criança entrar em <strong>/crianca</strong> e ver as tarefas dela.
              {accessMeta && (
                <>
                  {" "}Status:{" "}
                  <span className={`child-badge ${accessMeta.active ? "child-badge--on" : "child-badge--off"}`}>
                    {accessMeta.active ? "Ativo ✅" : accessMeta.revoked ? "Revogado" : "Sem código"}
                  </span>
                  {accessMeta.last_login_at && (
                    <> · último acesso: {new Date(accessMeta.last_login_at).toLocaleString("pt-BR")}</>
                  )}
                </>
              )}
            </p>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button className="btn-primary" disabled={accessBusy} onClick={genCode}>
                {accessMeta?.active ? "Gerar novo código" : "Gerar código de acesso"}
              </button>
              {accessMeta?.active && (
                <button className="btn-secondary" disabled={accessBusy} onClick={revokeCode}>
                  Revogar acesso
                </button>
              )}
            </div>
            {shownCode && (
              <div style={{ marginTop: 12 }}>
                <p className="muted">Anote agora — este código não será exibido de novo:</p>
                <p className="child-code-value" aria-label={`Código de acesso: ${shownCode}`}>{shownCode}</p>
                <button className="btn-secondary" onClick={copyCode}>Copiar código 📋</button>
              </div>
            )}
          </div>
        )}

        {childId && (
          <>
            <div style={{ display: "flex", gap: 8, marginBottom: 16 }}>
              <button className={tab === "grade" ? "btn-primary" : "btn-secondary"} onClick={() => setTab("grade")}>Grade escolar</button>
              <button className={tab === "atividades" ? "btn-primary" : "btn-secondary"} onClick={() => setTab("atividades")}>Atividades extras</button>
            </div>

            {tab === "grade" && (
              <div className="card">
                <h2>Grade semanal</h2>
                {schedules.length === 0 && <div className="empty">Sem aulas cadastradas.</div>}
                {schedules.map((s, i) => (
                  <div className="task" key={i}>
                    <div className="row">
                      <strong>{DAYS[s.weekday]}</strong>
                      <span>{s.start_time}–{s.end_time}</span>
                      <span className="chip-mat">{s.subject}</span>
                      <div className="spacer" style={{ flex: 1 }} />
                      <button className="btn-secondary" onClick={() => setSchedules(schedules.filter((_, j) => j !== i))}>Remover</button>
                    </div>
                  </div>
                ))}
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 12 }}>
                  <select aria-label="Dia" value={gDay} onChange={(e) => setGDay(Number(e.target.value))}>
                    {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
                  </select>
                  <input type="time" aria-label="Início" value={gStart} onChange={(e) => setGStart(e.target.value)} style={{ width: 110 }} />
                  <input type="time" aria-label="Fim" value={gEnd} onChange={(e) => setGEnd(e.target.value)} style={{ width: 110 }} />
                  <input type="text" aria-label="Matéria" value={gSubject} onChange={(e) => setGSubject(e.target.value)} style={{ width: 150 }} />
                  <button className="btn-secondary" onClick={addScheduleRow}>+ Aula</button>
                  <button className="btn-primary" disabled={busy || schedules.length === 0} onClick={saveSchedules}>Salvar grade</button>
                </div>
                <p className="muted">Salvar substitui a grade inteira (valida sobreposição e duração 30min–8h).</p>
              </div>
            )}

            {tab === "atividades" && (
              <div className="columns">
                <div className="card">
                  <h2>Atividades</h2>
                  {activities.length === 0 && <div className="empty">Nenhuma atividade extra.</div>}
                  {activities.map((a) => (
                    <div className="task" key={a.id}>
                      <div className="row">
                        <strong>{a.title}</strong>
                        <span className="muted">{a.weekday !== null && a.weekday !== undefined ? DAYS[a.weekday] : "—"} {a.start_time}–{a.end_time}</span>
                        {a.is_blocking && <span className="pill pill-agendada">bloqueia agenda</span>}
                      </div>
                      <div className="meta">Deslocamento: {a.travel_before_min} min antes · {a.recurrence}</div>
                      <div style={{ marginTop: 6 }}>
                        <button className="btn-secondary" style={{ minHeight: 36 }} disabled={busy} onClick={() => deleteActivity(a.id, a.title)}>
                          Excluir
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
                <div className="card">
                  <h2>Adicionar atividade extra</h2>
                  <form onSubmit={addActivity}>
                    <label htmlFor="a-title">Nome</label>
                    <input id="a-title" type="text" value={aTitle} onChange={(e) => setATitle(e.target.value)} required style={{ width: "100%" }} />
                    <label htmlFor="a-day">Dia da semana</label>
                    <select id="a-day" value={aDay} onChange={(e) => setADay(Number(e.target.value))} style={{ width: "100%" }}>
                      {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
                    </select>
                    <div style={{ display: "flex", gap: 8 }}>
                      <div style={{ flex: 1 }}>
                        <label htmlFor="a-start">Início</label>
                        <input id="a-start" type="time" value={aStart} onChange={(e) => setAStart(e.target.value)} style={{ width: "100%" }} />
                      </div>
                      <div style={{ flex: 1 }}>
                        <label htmlFor="a-end">Fim</label>
                        <input id="a-end" type="time" value={aEnd} onChange={(e) => setAEnd(e.target.value)} style={{ width: "100%" }} />
                      </div>
                    </div>
                    <label htmlFor="a-travel">Deslocamento antes (min)</label>
                    <input id="a-travel" type="text" inputMode="numeric" value={aTravel} onChange={(e) => setATravel(Number(e.target.value) || 0)} style={{ width: "100%" }} />
                    <label style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 12 }}>
                      <input type="checkbox" checked={aBlocking} onChange={(e) => setABlocking(e.target.checked)} style={{ minHeight: 24, width: 24 }} />
                      Bloqueia agenda (motor de slots respeita)
                    </label>
                    <button className="btn-primary" disabled={busy} style={{ width: "100%", marginTop: 12 }}>Salvar atividade</button>
                  </form>
                </div>
              </div>
            )}
          </>
        )}
      </main>
    </div>
  );
}
