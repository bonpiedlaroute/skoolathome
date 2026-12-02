<script lang="ts">
  // The quality of the day before (parent): every sheet the laptop made, read again after midnight
  // by a bigger model, with what went wrong question by question, and the trend of the last days.
  import { onMount } from "svelte";

  import { api, ApiError } from "../lib/api";
  import type { Criterion, QualityDay, QualityReport, SheetQuality } from "../lib/types";

  let { day, onexit, onday }: { day: string; onexit: () => void; onday: (day: string) => void } = $props();

  let report = $state<QualityReport | null>(null);
  let days = $state<QualityDay[]>([]);
  let error = $state("");

  const CRITERIA: [Criterion, string][] = [
    ["answer_correct", "réponse juste"],
    ["grounded", "dans le cours"],
    ["useful", "utile pour le contrôle"],
    ["feasible", "faisable telle quelle"],
  ];
  const label = (criterion: Criterion) => CRITERIA.find(([key]) => key === criterion)?.[1] ?? criterion;
  const KINDS: Record<string, string> = {
    exercises: "exercices",
    test_revision: "révision de contrôle",
    quick_quiz: "quiz",
    lesson_recap: "cours en clair",
  };
  const percent = (value: number | null | undefined) => (value === null || value === undefined ? "—" : `${Math.round(value * 100)} %`);
  const longDay = (iso: string) =>
    new Date(`${iso}T12:00:00`).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });
  const shortDay = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString("fr-FR", { weekday: "short", day: "numeric" });
  const tone = (value: number | null | undefined) => (value === null || value === undefined ? "" : value >= 0.8 ? "good" : value >= 0.6 ? "" : "bad");

  // Oldest first, so the trend reads from left to right.
  const trend = $derived([...days].reverse().slice(-14));

  function duration(sheet: SheetQuality): string {
    if (!sheet.minutes_asked) return `${sheet.minutes_made} min`;
    return `${sheet.minutes_made} min sur ${sheet.minutes_asked} demandées`;
  }

  async function load() {
    error = "";
    try {
      [report, days] = await Promise.all([api.quality(day || "latest"), api.qualityDays()]);
    } catch (problem) {
      report = null;
      error = problem instanceof ApiError && problem.status === 404
        ? "Pas encore de relevé : le premier arrive la nuit qui suit, si l'ordinateur reste allumé après minuit."
        : "Impossible de charger le relevé.";
    }
  }

  onMount(load);
</script>

<button class="link" onclick={onexit}>← Retour aux fiches</button>
<h1>Qualité des fiches</h1>
{#if error}<p class="muted">{error}</p>{/if}

{#if trend.length > 1}
  <div class="card">
    <div class="muted small">Questions sans problème, jour après jour</div>
    <div class="trend">
      {#each trend as d (d.day)}
        {@const value = d.indicators.passed}
        <button class="bar" class:current={report?.day === d.day} onclick={() => onday(d.day)}
          title="{shortDay(d.day)} : {percent(value)}" aria-label="{longDay(d.day)} : {percent(value)}">
          <span class="track"><span class="fill {tone(value)}" style="height:{value === null || value === undefined ? 4 : Math.max(4, value * 100)}%"></span></span>
          <span class="when">{shortDay(d.day)}</span>
        </button>
      {/each}
    </div>
  </div>
{/if}

{#if report}
  <h2 class="day">{longDay(report.day).replace(/^./, (c) => c.toUpperCase())}</h2>
  <p>{report.summary}</p>

  <div class="tiles">
    <div class="tile"><strong>{report.indicators.made ?? 0}</strong><span>fiche(s) faite(s)</span></div>
    <div class="tile"><strong class={report.indicators.abstained ? "bad" : ""}>{report.indicators.abstained ?? 0}</strong><span>abandon(s)</span></div>
    <div class="tile"><strong class={tone(report.indicators.passed)}>{percent(report.indicators.passed)}</strong><span>questions sans problème</span></div>
    <div class="tile"><strong class={tone(report.indicators.answer_correct)}>{percent(report.indicators.answer_correct)}</strong><span>corrigés justes</span></div>
    <div class="tile"><strong>{percent(report.indicators.minutes)}</strong><span>de la durée demandée</span></div>
    <div class="tile"><strong>{report.child.answered ? percent(report.indicators.child_right) : "—"}</strong><span>réponses justes de l'enfant</span></div>
  </div>

  {#each report.sheets as sheet (sheet.id)}
    <div class="card">
      <div class="muted small">
        {sheet.subject} · {KINDS[sheet.kind] ?? sheet.kind}{sheet.requested ? " · demandée" : ""}
      </div>
      {#if sheet.status === "abstained"}
        <p class="bad" style="margin:0.3rem 0">Pas faite : {sheet.reason}</p>
      {:else}
        <div class="row spread">
          <strong>{sheet.title}</strong>
          {#if sheet.score !== null}<span class="score {tone(sheet.score / 100)}">{sheet.score} %</span>{/if}
        </div>
        <p class="muted small" style="margin:0.3rem 0">
          {duration(sheet)} · {sheet.items} questions{sheet.left_out ? ` (${sheet.left_out} écartée${sheet.left_out > 1 ? "s" : ""})` : ""} ·
          {sheet.attempts} essai{sheet.attempts > 1 ? "s" : ""}
        </p>
        {#if sheet.sources.length}<p class="muted small" style="margin:0 0 0.4rem">D'après : {sheet.sources.join(", ")}</p>{/if}
        {#if sheet.night && sheet.night.checked}
          <div class="criteria">
            {#each CRITERIA as [key, name] (key)}
              {@const value = sheet.night.rates[key]}
              <div class="criterion">
                <span>{name}</span>
                <span class="meter"><span class="fill {tone(value)}" style="width:{(value ?? 0) * 100}%"></span></span>
                <span class="value">{percent(value)}</span>
              </div>
            {/each}
          </div>
          {#if sheet.night.variety}<p class="small" style="margin:0.4rem 0 0">Variété des exercices : {sheet.night.variety}/5</p>{/if}
          {#if sheet.night.missing}<p class="small" style="margin:0.4rem 0 0">À travailler en plus : {sheet.night.missing}</p>{/if}
          {#if sheet.night.findings.length}
            <ul class="findings">
              {#each sheet.night.findings as finding (finding.item_id)}
                <li>
                  <strong>{finding.item_id.replace("q", "Question ")}</strong>
                  <span class="bad small"> · {finding.failed.map(label).join(", ")} en défaut</span>
                  <div>{finding.problem}</div>
                  <div class="muted small">« {finding.prompt} »</div>
                </li>
              {/each}
            </ul>
          {/if}
        {:else if sheet.night?.error}
          <p class="muted small">Pas relue : {sheet.night.error}</p>
        {:else}
          <p class="muted small">Pas relue cette nuit.</p>
        {/if}
      {/if}
    </div>
  {/each}

  {#if report.child.answered || report.child.reports.length}
    <div class="card">
      <strong>Côté enfant</strong>
      <p style="margin:0.3rem 0">
        {report.child.answered} réponse(s), {report.child.right} juste(s){report.child.finished ? `, ${report.child.finished} fiche(s) terminée(s)` : ""}.
      </p>
      {#if report.child.reports.length}
        <p class="muted small" style="margin:0">Signalements : {report.child.reports.join(" · ")}</p>
      {/if}
    </div>
  {/if}

  <p class="muted small">
    {report.judge_model ? `Relu par ${report.judge_model}` : "Chiffres du code seulement, sans relecture"} ·
    {new Date(report.generated_at).toLocaleString("fr-FR", { weekday: "short", hour: "2-digit", minute: "2-digit" })}.
    Le détail de chaque fiche est dans Langfuse (notes night.*).
  </p>
{/if}

<style>
  .small { font-size: 0.86rem; }
  .day { margin-top: 1.2rem; }
  .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(8.5rem, 1fr)); gap: 0.6rem; margin: 0.8rem 0; }
  .tile { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 0.7rem; display: flex; flex-direction: column; gap: 0.2rem; }
  .tile strong { font-size: 1.35rem; }
  .tile span { font-size: 0.82rem; color: var(--muted); }
  .score { font-weight: 700; font-size: 1.1rem; }
  .criteria { display: grid; gap: 0.3rem; }
  .criterion { display: grid; grid-template-columns: minmax(0, 11rem) minmax(0, 1fr) 3.2rem; gap: 0.5rem; align-items: center; font-size: 0.86rem; }
  .meter { height: 0.5rem; background: var(--line); border-radius: 4px; overflow: hidden; }
  .meter .fill { display: block; height: 100%; background: var(--accent); }
  .value { text-align: right; }
  .fill.good { background: var(--good); }
  .fill.bad { background: var(--bad); }
  .findings { margin: 0.6rem 0 0; padding-left: 1.1rem; display: grid; gap: 0.5rem; }
  .trend { display: flex; gap: 0.3rem; align-items: flex-end; height: 6.5rem; margin-top: 0.5rem; overflow-x: auto; }
  .bar { flex: 1 0 1.8rem; min-height: 0; height: 100%; padding: 0; border: none; background: none; display: flex; flex-direction: column; justify-content: flex-end; align-items: stretch; gap: 0.2rem; border-radius: 0; }
  .bar .track { flex: 1; display: flex; align-items: flex-end; }
  .bar .fill { display: block; width: 100%; background: var(--accent); border-radius: 4px 4px 0 0; }
  .bar.current .fill { outline: 2px solid var(--ink); }
  .bar .when { font-size: 0.68rem; color: var(--muted); text-align: center; white-space: nowrap; }
</style>
