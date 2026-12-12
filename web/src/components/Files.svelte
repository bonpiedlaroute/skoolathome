<script lang="ts">
  // The teacher's files and web pages, as chips: a file online opens, one still on École Directe
  // is only named. Shared by the suggested sheets and the agenda.
  import { fileSize, kindOf } from "../lib/home";
  import type { HomeDocument, HomeLink } from "../lib/types";

  let {
    files = [],
    links = [],
    documents = {},
  }: {
    files?: HomeDocument[];
    links?: HomeLink[];
    documents?: Record<string, string>; // sha256 -> link, for the files online
  } = $props();
</script>

{#if files.length || links.length}
  <div class="files" aria-label="Pour aller plus loin">
    {#each files as file, i (`${file.sha256 ?? file.name}-${i}`)}
      {@const link = file.sha256 ? documents[file.sha256] : undefined}
      {#if link}
        <a class="file" href={link} target="_blank" rel="noopener" title="Ouvrir {file.name}">
          <span class="kind">{kindOf(file.name)}</span>
          <span class="label">{file.name}</span>
          {#if file.size}<span class="size">{fileSize(file.size)}</span>{/if}
        </a>
      {:else}
        <span class="file off" title="Pas encore récupéré : il est sur École Directe">
          <span class="kind">{kindOf(file.name)}</span>
          <span class="label">{file.name}</span>
          <span class="size">sur École Directe</span>
        </span>
      {/if}
    {/each}
    {#each links as page, i (`${page.url}-${i}`)}
      <a class="file web" href={page.url} target="_blank" rel="noopener noreferrer" title={page.url}>
        <span class="kind">Lien</span>
        <span class="label">{page.label}</span>
        <span class="size" aria-hidden="true">↗</span>
      </a>
    {/each}
  </div>
{/if}

<style>
  .files { display: flex; flex-wrap: wrap; gap: 0.4rem; margin-top: 0.5rem; }
  .file {
    display: inline-flex; align-items: center; gap: 0.45rem; max-width: 100%; min-height: 2.4rem;
    padding: 0.3rem 0.7rem 0.3rem 0.35rem; border: 1px solid var(--line); border-radius: 10px;
    color: var(--ink); text-decoration: none; background: var(--card); font-size: 0.85rem;
  }
  a.file:hover { border-color: var(--accent); }
  .file .kind {
    flex: none; font-size: 0.66rem; font-weight: 700; letter-spacing: 0.04em; text-transform: uppercase;
    border-radius: 6px; padding: 0.2rem 0.4rem; background: hsl(var(--h, 212) 62% 50% / 0.14);
  }
  .file.web .kind { background: var(--hint-bg); }
  .file .label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .file .size { flex: none; color: var(--muted); font-size: 0.75rem; }
  .file.off { opacity: 0.65; border-style: dashed; }
</style>
