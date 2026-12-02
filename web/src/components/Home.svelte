<script lang="ts">
  import { onMount } from "svelte";

  import { api, ApiError, warmCache } from "../lib/api";
  import { isoDay, nextSchoolDay, suggestionsFor } from "../lib/home";
  import { outbox } from "../lib/outbox.svelte";
  import { formatLabel, isPast } from "../lib/sheet";
  import type { Device, Explanation, HomeData, SheetSummary } from "../lib/types";
  import GradesBlock from "./GradesBlock.svelte";
  import Notifications from "./Notifications.svelte";
  import SuggestionsBlock from "./SuggestionsBlock.svelte";
  import UpcomingBlock from "./UpcomingBlock.svelte";

  let {
    device,
    onopen,
    ondevices,
    onrequests,
    oninstructions,
    onreview,
    onquality,
  }: {
    device: Device;
    onopen: (id: string, how?: "review") => void;
    ondevices: () => void;
    onrequests: () => void;
    oninstructions: () => void;
    onreview: () => void;
    onquality: () => void;
  } = $props();

  let sheets = $state<SheetSummary[] | null>(null);
  // « Je n'ai pas compris »: explanations ready and not rated yet, or still waiting (T29).
  let explanations = $state<Explanation[]>([]);
  const shown = $derived(explanations.filter((e) => e.status === "pending" || (e.status === "done" && e.helped === null)));
  let error = $state("");
  let offline = $state(!navigator.onLine);
  // The three blocks: computed by the laptop after each collection (null: not sent yet).
  let dashboard = $state<HomeData | null>(null);
  // Why the blocks are missing, instead of a page that silently shows only the sheets.
  let dashboardError = $state<"migrate" | "offline" | "failed" | null>(null);
  const today = isoDay(new Date());
  const page = $derived(dashboard?.home ?? null);
  const next = $derived(page ? nextSchoolDay(page, today) : null);
  const suggestions = $derived(page ? suggestionsFor(page, today, next) : []);
  const collected = $derived(
    page?.collected_at
      ? new Date(page.collected_at).toLocaleString("fr-FR", { weekday: "long", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" })
      : "",
  );
  const stale = $derived(page?.collected_at ? Date.now() - new Date(page.collected_at).getTime() > 2 * 86_400_000 : false);
  const title = new Date().toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });

  const day = (iso: string) =>
    new Date(`${iso}T12:00:00`).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });

  // Sheets whose date has passed go below, folded: the list keeps what is to do now.
  const current = $derived((sheets ?? []).filter((s) => !isPast(s, today)));
  const past = $derived((sheets ?? []).filter((s) => isPast(s, today)));
  let removeError = $state("");

  async function remove(sheet: SheetSummary) {
    if (!confirm(`Retirer « ${sheet.title} » de la liste, sur tous les appareils ? Les réponses déjà données sont gardées.`)) return;
    removeError = "";
    try {
      await api.hideSheet(sheet.id);
      sheets = (sheets ?? []).filter((s) => s.id !== sheet.id);
    } catch {
      removeError = "Impossible de retirer la fiche. Vérifie la connexion.";
    }
  }

  function status(sheet: SheetSummary): string {
    if (sheet.answered === 0) return `${sheet.items} questions · environ ${sheet.estimated_minutes} min`;
    if (sheet.answered < sheet.items) return `En cours : ${sheet.answered}/${sheet.items}`;
    return `Terminée : ${sheet.correct}/${sheet.items}`;
  }

  onMount(() => {
    const update = () => (offline = !navigator.onLine);
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    api.home().then(
      (found) => (dashboard = found),
      (failure) => {
        // The service worker answers 503 « offline » itself: only the API's own 503 says to migrate.
        dashboardError =
          failure instanceof ApiError && failure.status === 503 && failure.message.includes("migrate")
            ? "migrate"
            : navigator.onLine && !(failure instanceof ApiError && failure.message === "offline")
              ? "failed"
              : "offline";
      },
    );
    (async () => {
      try {
        sheets = await api.sheets();
      } catch {
        error = navigator.onLine
          ? "Impossible de charger les fiches."
          : "Pas de connexion, et les fiches n'ont pas encore été chargées sur cet appareil.";
        return;
      }
      if (navigator.serviceWorker?.controller) void warmCache();
      api.explanations().then((found) => (explanations = found), () => {});
    })();
    return () => {
      window.removeEventListener("online", update);
      window.removeEventListener("offline", update);
    };
  });
</script>

<div class="row spread">
  <h1 class="today">{title.charAt(0).toUpperCase() + title.slice(1)}</h1>
  {#if device.role === "parent"}
    <div class="row">
      <button class="link" onclick={onrequests}>Demander une fiche</button>
      <button class="link" onclick={oninstructions}>Consignes</button>
      <button class="link" onclick={onreview}>Bilan</button>
      <button class="link" onclick={onquality}>Qualité</button>
      <button class="link" onclick={ondevices}>Appareils</button>
    </div>
  {/if}
</div>

{#if offline || outbox.pending > 0}
  <p class="hint" role="status">
    {offline ? "Pas de connexion : tu peux quand même faire les fiches déjà chargées." : ""}
    {outbox.pending > 0 ? ` ${outbox.pending} réponse${outbox.pending > 1 ? "s" : ""} en attente d'envoi.` : ""}
  </p>
{/if}

{#each shown as e (e.id)}
  <div class="card row spread">
    <span>{e.status === "pending" ? "Explication demandée : réponse dès que l'ordinateur est allumé." : "Ton explication est prête."}</span>
    {#if e.status === "done"}<a class="button primary" href="#/explanation/{encodeURIComponent(e.id)}">Lire</a>{/if}
  </div>
{/each}

{#if page}
  <div class="dashboard">
    <UpcomingBlock {page} {today} {next} />
    <GradesBlock subjects={page.grades} averages={page.averages ?? null} />
    <SuggestionsBlock {suggestions} sheets={dashboard?.sheets ?? {}} requested={dashboard?.requested ?? []} {today}
      documents={dashboard?.documents ?? {}}
      role={device.role} onopen={(id) => onopen(id)} />
  </div>
  {#if collected}
    <p class="muted source" class:stale>D'après École Directe, relevé le {collected}.</p>
  {/if}
{:else if dashboard}
  <div class="card"><p class="muted">Le tableau de bord arrive après la prochaine collecte de l'ordinateur.</p></div>
{:else if dashboardError}
  <div class="card" role="status">
    {#if dashboardError === "offline"}
      <p class="muted">Pas de connexion : le tableau de bord s'affichera dès que l'appareil sera en ligne.</p>
    {:else if dashboardError === "migrate"}
      <p class="muted">Le tableau de bord n'est pas encore disponible : le serveur attend une mise à jour.</p>
      {#if device.role === "parent"}
        <p class="muted fix">Sur l'ordinateur : <code>DATABASE_URL='…' uv run skoolathome api migrate</code></p>
      {/if}
    {:else}
      <p class="muted">Le tableau de bord n'a pas pu être chargé. Réessaie dans un moment.</p>
    {/if}
  </div>
{:else}
  <p class="muted">Chargement du tableau de bord…</p>
{/if}

<h2 class="sheets-title">Tes fiches</h2>

{#if error}
  <p class="error">{error}</p>
{:else if sheets === null}
  <p class="muted">Chargement…</p>
{:else if sheets.length === 0}
  <div class="card"><p>Aucune fiche pour l'instant. Reviens ce soir !</p></div>
{:else}
  {#if removeError}<p class="error">{removeError}</p>{/if}
  {#if current.length === 0}
    <div class="card"><p>Rien à faire pour l'instant. Reviens ce soir !</p></div>
  {/if}
  {#each current as sheet (sheet.id)}{@render card(sheet)}{/each}
  {#if past.length}
    <details class="past">
      <summary>Fiches passées ({past.length})</summary>
      {#each past as sheet (sheet.id)}{@render card(sheet)}{/each}
    </details>
  {/if}
{/if}

{#snippet card(sheet: SheetSummary)}
  <div class="card">
    <div class="muted">
      {sheet.subject} · {formatLabel(sheet.type)} · {day(sheet.visible_from)}{sheet.due_by ? ` · pour le ${day(sheet.due_by)}` : ""}
    </div>
    <h2 style="margin:0.3rem 0">{sheet.title}</h2>
    <div class="row spread">
      <span class={sheet.answered >= sheet.items ? "good" : "muted"}>{status(sheet)}</span>
      <button class="primary" onclick={() => onopen(sheet.id)}>
        {sheet.answered === 0 ? "Commencer" : sheet.answered < sheet.items ? "Reprendre" : "Ouvrir"}
      </button>
    </div>
    {#if sheet.to_review > 0}
      <div class="row spread" style="margin-top:0.6rem">
        <span>{sheet.to_review} point{sheet.to_review > 1 ? "s" : ""} à voir ensemble</span>
        <button onclick={() => onopen(sheet.id, "review")}>Voir ensemble</button>
      </div>
    {/if}
    {#if sheet.pdf || device.role === "parent"}
      <div class="row actions">
        {#if sheet.pdf}
          <a class="link" href={sheet.pdf} target="_blank" rel="noopener">PDF à imprimer</a>
        {/if}
        {#if device.role === "parent"}
          <button class="link remove" onclick={() => remove(sheet)}>Retirer</button>
        {/if}
      </div>
    {/if}
  </div>
{/snippet}

<Notifications />

<style>
  .today { margin-bottom: 0.4rem; }
  /* minmax(0, 1fr): a long file name is cut with « … », it never widens the page on a phone. */
  .dashboard { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0; }
  .source { font-size: 0.82rem; margin: 0.2rem 0 0; }
  .source.stale { color: var(--bad); }
  .sheets-title { margin-top: 1.6rem; }
  .fix { font-size: 0.85rem; margin-top: 0.4rem; overflow-wrap: anywhere; }
  .actions { gap: 1.2rem; margin-top: 0.5rem; font-size: 0.9rem; }
  .remove { color: var(--muted); }
  .past { margin-top: 1.2rem; }
  .past summary { cursor: pointer; font-weight: 600; padding: 0.4rem 0; }
</style>
