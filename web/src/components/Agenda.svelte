<script lang="ts">
  // The whole notebook, day by day, as École Directe shows it: the lessons of the day, then for each
  // subject what was done in class and the work due that day. Two weeks back, two weeks ahead:
  // « what did they do yesterday? ». From the home page the laptop sends, so it also works offline.
  import { onMount } from "svelte";

  import { api } from "../lib/api";
  import { agendaStart, agendaTitle, daysFrom, frDay, hue, isoDay, shortDay } from "../lib/home";
  import type { AgendaDay, HomeData } from "../lib/types";
  import Files from "./Files.svelte";

  let { day, onexit, onday }: { day: string | null; onexit: () => void; onday: (day: string) => void } = $props();

  const today = isoDay(new Date());
  let data = $state<HomeData | null>(null);
  let error = $state("");

  const days = $derived<AgendaDay[]>(data?.home?.agenda ?? []);
  const shown = $derived(agendaStart(days.map((d) => d.day), today, day));
  const current = $derived(days.find((d) => d.day === shown) ?? null);
  const index = $derived(days.findIndex((d) => d.day === shown));
  const longDate = (iso: string) =>
    new Date(`${iso}T12:00:00`).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });

  let strip = $state<HTMLElement | null>(null);
  $effect(() => {
    // Keep the chosen day in view in the strip of days.
    shown;
    strip?.querySelector<HTMLElement>("[aria-current='date']")?.scrollIntoView({ block: "nearest", inline: "center" });
  });

  onMount(async () => {
    try {
      data = await api.home();
    } catch {
      error = "Impossible de charger l'agenda. Vérifie la connexion.";
    }
  });
</script>

<button class="link" onclick={onexit}>← Retour</button>
<h1>Agenda</h1>
{#if error}<p class="error">{error}</p>{/if}

{#if data && days.length === 0}
  <p class="muted">L'agenda arrive avec la prochaine lecture d'École Directe par l'ordinateur.</p>
{/if}

{#if days.length}
  <nav class="strip" bind:this={strip} aria-label="Jours">
    {#each days as d (d.day)}
      <button class="chip" class:today={d.day === today} class:past={d.day < today}
        aria-current={d.day === shown ? "date" : undefined} onclick={() => onday(d.day)}>
        {shortDay(d.day)}
      </button>
    {/each}
  </nav>
{/if}

{#if current}
  <div class="row spread nav">
    <button class="link" disabled={index <= 0} onclick={() => onday(days[index - 1].day)} aria-label="Jour d'avant">←</button>
    <div class="title">
      <h2>{agendaTitle(current.day, today)}</h2>
      {#if daysFrom(today, current.day) >= -2 && daysFrom(today, current.day) <= 1}<span class="muted">{longDate(current.day)}</span>{/if}
    </div>
    <button class="link" disabled={index >= days.length - 1} onclick={() => onday(days[index + 1].day)} aria-label="Jour d'après">→</button>
  </div>

  {#if current.slots.length}
    <section class="card">
      <ol class="timeline">
        {#each current.slots as slot, i (`${slot.starts}-${slot.subject_code}-${i}`)}
          <li class:cancelled={slot.cancelled} style="--h: {hue(slot.subject_code)}">
            <span class="time">{slot.starts}</span>
            <span class="dot" aria-hidden="true"></span>
            <span class="subject">{slot.subject}</span>
            {#if slot.room}<span class="muted small">{slot.room}</span>{/if}
            {#if slot.cancelled}<span class="tag bad">annulé</span>{/if}
          </li>
        {/each}
      </ol>
    </section>
  {/if}

  {#each current.subjects as subject (subject.subject_code)}
    <article class="card subject-card" style="--h: {hue(subject.subject_code)}">
      <h3>{subject.subject}</h3>
      {#if subject.lesson || subject.documents.length || subject.links.length}
        <div class="part">
          <span class="eyebrow">Contenu de séance</span>
          {#if subject.lesson}<p class="written">{subject.lesson}</p>{/if}
          <Files files={subject.documents} links={subject.links} documents={data?.documents ?? {}} />
        </div>
      {/if}
      {#if subject.homework.length}
        <div class="part">
          <span class="eyebrow">Travail à faire pour ce jour</span>
          {#each subject.homework as work, i (i)}
            <div class="work">
              <div class="tags">
                {#if work.test}<span class="tag bad">contrôle</span>{/if}
                {#if work.done}<span class="tag good">fait</span>{/if}
                {#if work.given_on}<span class="muted small">donné le {frDay(work.given_on)}</span>{/if}
              </div>
              {#if work.text}<p class="written">{work.text}</p>{/if}
              <Files files={work.documents} />
            </div>
          {/each}
        </div>
      {/if}
    </article>
  {:else}
    <p class="muted">Rien d'écrit dans le cahier de texte pour ce jour-là.</p>
  {/each}

  {#if data?.home?.collected_at}
    <p class="muted small">D'après École Directe, relevé le
      {new Date(data.home.collected_at).toLocaleString("fr-FR", { weekday: "long", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" })}.</p>
  {/if}
{/if}

<style>
  .small { font-size: 0.85rem; }
  .strip { display: flex; gap: 0.35rem; overflow-x: auto; padding: 0.2rem 0 0.5rem; margin: 0.4rem 0 0.6rem; scrollbar-width: thin; }
  .chip {
    flex: none; min-height: 2.4rem; padding: 0.3rem 0.7rem; border-radius: 999px; border: 1px solid var(--line);
    background: var(--card); color: var(--ink); font-size: 0.85rem; text-transform: capitalize;
  }
  .chip.past { color: var(--muted); }
  .chip.today { border-color: var(--accent); font-weight: 700; color: var(--ink); }
  .chip[aria-current="date"] { background: var(--accent); border-color: var(--accent); color: var(--card); }
  .nav { align-items: center; margin: 0.3rem 0 0.6rem; }
  .nav .link { font-size: 1.3rem; min-width: 2.6rem; min-height: 2.6rem; }
  .nav .link:disabled { opacity: 0.3; }
  .title { text-align: center; }
  .title h2 { margin: 0; font-size: 1.35rem; }
  .timeline { list-style: none; margin: 0; padding: 0; }
  .timeline li { display: flex; align-items: center; gap: 0.7rem; padding: 0.4rem 0; border-bottom: 1px dashed var(--line); flex-wrap: wrap; }
  .timeline li:last-child { border-bottom: none; }
  .time { font-variant-numeric: tabular-nums; color: var(--muted); width: 3.2rem; font-size: 0.95rem; }
  .dot { width: 0.7rem; height: 0.7rem; border-radius: 50%; background: hsl(var(--h) 62% 50%); flex: none; }
  .subject { font-weight: 600; }
  .cancelled .subject { text-decoration: line-through; color: var(--muted); font-weight: 400; }
  .subject-card { border-left: 4px solid hsl(var(--h) 62% 50%); }
  .subject-card h3 { margin: 0 0 0.3rem; font-size: 1.05rem; }
  .part { margin-top: 0.6rem; }
  .eyebrow { display: block; font-size: 0.7rem; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); }
  .written { white-space: pre-line; overflow-wrap: anywhere; margin: 0.25rem 0 0; line-height: 1.45; }
  .work + .work { margin-top: 0.6rem; padding-top: 0.5rem; border-top: 1px dashed var(--line); }
  .tags { display: flex; gap: 0.4rem; align-items: center; flex-wrap: wrap; margin-top: 0.25rem; }
  .tag { font-size: 0.75rem; border-radius: 999px; padding: 0.1rem 0.55rem; font-weight: 600; }
  .tag.bad { background: var(--bad-bg); color: var(--bad); }
  .tag.good { background: var(--good-bg); color: var(--good); }
</style>
