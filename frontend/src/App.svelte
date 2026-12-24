<script lang="ts">
  import { onMount, tick } from 'svelte'
  import { ApiError, deleteJob, downloadUrl, loadCatalog, loadJob, upload } from './api'
  import type { Catalog, Category, Converter, Job, Value } from './api'
  import { CATEGORIES, extensionOf, formatName, formatSize, likelyTarget, targetsFor, visibleOptions } from './logic'
  import type { Target } from './logic'
  import OptionField from './OptionField.svelte'

  type Phase = 'choose' | 'upload' | 'wait' | 'done' | 'gone'
  const MB = 1024 * 1024

  let catalog = $state.raw<Catalog | null>(null)
  let files = $state.raw<File[]>([])
  let target = $state.raw<Target | null>(null)
  let values = $state<Record<string, Value>>({})
  let phase = $state<Phase>('choose')
  let job = $state.raw<Job | null>(null)
  let sent = $state(0)
  let error = $state('')
  let dragging = $state(false)

  let picker: HTMLInputElement
  let heading = $state<HTMLElement>()
  let abort = new AbortController()
  let preset: Converter | null = null
  let run = 0 // answers belonging to an earlier run are ignored

  const exts = $derived(catalog ? files.map((f) => extensionOf(f.name, catalog!)) : [])
  const kinds = $derived([...new Set(exts)])
  const targets = $derived(catalog ? targetsFor(exts, catalog) : [])
  const formats = $derived(targets.filter((t) => !t.converter.tool))
  const tools = $derived([...new Map(targets.filter((t) => t.converter.tool).map((t) => [t.converter.id, t])).values()])
  const options = $derived(target ? visibleOptions(target, exts, values) : [])
  const busy = $derived(phase === 'upload' || phase === 'wait')
  const category = $derived<Category | null>(
    target?.converter.category ?? catalog?.converters.find((c) => c.inputs.includes(exts[0] ?? ''))?.category ?? null,
  )
  const problem = $derived.by(() => {
    if (!catalog || !files.length) return ''
    const { limits } = catalog
    const unknown = files.find((_, i) => !catalog!.converters.some((c) => c.inputs.includes(exts[i]!)))
    if (unknown) return `“${unknown.name}” has a format that is not supported. Remove it to continue.`
    if (files.length > limits.files) return `You can convert up to ${limits.files} files at once. Remove some to continue.`
    const large = files.find((f) => f.size > limits.file_mb * MB)
    if (large) return `“${large.name}” is larger than ${limits.file_mb} MB. Remove it to continue.`
    if (files.reduce((n, f) => n + f.size, 0) > limits.job_mb * MB)
      return `Together these files are larger than ${limits.job_mb} MB. Remove some to continue.`
    if (files.some((f) => !f.size)) return 'One of these files is empty. Remove it to continue.'
    if (!targets.length) return 'These files have no target format in common. Convert them separately.'
    if (target && files.length < target.converter.min_files) return `Add at least one more file to ${target.converter.name.replace(/^./, (c) => c.toLowerCase())}.`
    return ''
  })
  const fill = $derived(phase === 'upload' ? sent * 0.3 : phase === 'wait' ? 0.3 + (job?.progress ?? 0) * 0.7 : 1)
  const failed = $derived(job?.files.filter((f) => f.error) ?? [])
  const action = $derived.by(() => {
    if (!target) return 'Convert'
    if (target.converter.tool) return target.converter.name
    const what = files.length > 1 ? `${files.length} files` : 'file'
    return `Convert ${what} to ${formatName(target.output)}`
  })

  onMount(async () => {
    try {
      catalog = await loadCatalog()
    } catch (e) {
      error = (e as Error).message
    }
  })

  function choose(next: Target) {
    if (next.converter !== target?.converter)
      values = Object.fromEntries(next.converter.options.map((o) => [o.key, o.default]))
    target = next
  }

  function setFiles(next: File[]) {
    files = next
    error = ''
    if (!catalog) return
    if (!next.length) return reset()
    phase = 'choose'
    const wanted = targets.find((t) => preset && t.converter.id === preset.id && !next.some((f) => extensionOf(f.name, catalog!) === t.output && !preset!.tool))
      ?? targets.find((t) => t.converter.id === target?.converter.id && t.output === target.output)
      ?? likelyTarget(targets, exts)
    preset = null
    if (wanted) choose(wanted)
    else target = null
  }

  async function add(list: FileList | File[] | null | undefined) {
    if (!list?.length || busy) return
    const first = !files.length || phase !== 'choose'
    setFiles(first ? [...list] : [...files, ...list])
    if (first) {
      await tick()
      heading?.focus()
      scrollTo({ top: 0 })
    }
  }

  function browse(converter: Converter | null = null) {
    preset = converter
    picker.accept = converter ? converter.inputs.flatMap((i) => [i, ...aliasesOf(i)]).map((i) => `.${i}`).join() : ''
    picker.value = ''
    picker.click()
  }

  const aliasesOf = (ext: string) =>
    Object.entries(catalog?.aliases ?? {}).filter(([, to]) => to === ext).map(([from]) => from)

  function move(index: number, by: number) {
    const next = [...files]
    const [file] = next.splice(index, 1)
    next.splice(index + by, 0, file!)
    files = next
  }

  function reset() {
    run++
    files = []
    target = null
    job = null
    error = ''
    phase = 'choose'
  }

  async function convert(event: Event) {
    event.preventDefault()
    if (!target || problem || busy) return
    const mine = ++run
    error = ''
    job = null
    sent = 0
    phase = 'upload'
    abort = new AbortController()
    const chosen = Object.fromEntries(options.map((o) => [o.key, values[o.key] ?? null]))
    try {
      const started = await upload(files, target.converter.id, target.output, chosen, (n) => (sent = n), abort.signal)
      if (mine !== run) return void deleteJob(started.id)
      job = started
      phase = 'wait'
      let misses = 0
      while (mine === run) {
        await new Promise((r) => setTimeout(r, 700))
        if (mine !== run) return
        try {
          const now = await loadJob(started.id)
          if (mine !== run) return
          job = now
          misses = 0
        } catch (e) {
          // A short interruption of the connection does not affect the conversion.
          if ((e as ApiError).status === 404 || ++misses > 15) throw e
          continue
        }
        if (job.status === 'failed') throw new ApiError(job.error ?? 'The conversion failed.')
        if (job.status === 'done') break
      }
      if (mine !== run) return
      phase = 'done'
      download()
      watch(mine, started.id, Date.now() + (job.expires_in ?? 600) * 1000)
    } catch (e) {
      if (mine !== run) return
      if ((e as Error).name !== 'AbortError') error = (e as Error).message
      job = null
      phase = 'choose'
    }
  }

  function download() {
    if (!job) return
    const link = document.createElement('a')
    link.href = downloadUrl(job.id)
    link.download = ''
    document.body.append(link)
    link.click()
    link.remove()
  }

  /** Find out when the server has deleted the result, which means that the download is complete. */
  async function watch(mine: number, id: string, expires: number) {
    while (mine === run) {
      await new Promise((r) => setTimeout(r, 1500))
      if (mine !== run) return
      try {
        await loadJob(id)
      } catch (e) {
        if ((e as ApiError).status !== 404) continue
        if (mine !== run) return
        if (Date.now() > expires - 5000) error = 'The result was not downloaded in time and has been deleted.'
        phase = 'gone'
        return
      }
    }
  }

  function cancel() {
    run++
    abort.abort()
    if (job) deleteJob(job.id)
    job = null
    phase = 'choose'
  }

  function removeNow() {
    run++
    if (job) deleteJob(job.id)
    phase = 'gone'
  }

  function leaving() {
    if (phase === 'wait' && job) deleteJob(job.id)
  }

  const isFileDrag = (e: DragEvent) => e.dataTransfer?.types.includes('Files') ?? false
</script>

<svelte:window
  onpagehide={leaving}
  onbeforeunload={(e) => busy && e.preventDefault()}
  ondragover={(e) => {
    if (!isFileDrag(e)) return
    e.preventDefault()
    dragging = !busy
  }}
  ondragleave={(e) => !e.relatedTarget && (dragging = false)}
  ondrop={(e) => {
    if (!isFileDrag(e)) return
    e.preventDefault()
    dragging = false
    add(e.dataTransfer?.files)
  }}
  onpaste={(e) => add(e.clipboardData?.files)}
/>

<input bind:this={picker} type="file" multiple hidden onchange={() => add(picker.files)} />

<header>
  <button class="brand" onclick={() => (busy ? cancel() : null, reset())}>Plainconvert</button>
  <a href="/api/docs">API</a>
</header>

<main class={[category, { dragging }]}>
  {#if !files.length}
    <section class="intro">
      <h1>Drop a file.<br />Get the format you need.</h1>
      <button class="primary" onclick={() => browse()} disabled={!catalog}>Choose files</button>
      <p>
        No account and no ads. Files are deleted from the server right after the conversion{catalog
          ? `, and can be up to ${catalog.limits.file_mb} MB each`
          : ''}.
      </p>
      {#if error}<p class="problem" role="alert">{error}</p>{/if}
    </section>
    {#if catalog}
      <div class="bands">
        {#each Object.entries(CATEGORIES) as [key, label] (key)}
          <section class="band {key}">
            <h2>{label}</h2>
            <ul>
              {#each catalog.converters.filter((c) => c.category === key) as converter (converter.id)}
                <li>
                  <button onclick={() => browse(converter)}>{converter.name}</button>
                  <p>
                    {converter.tool || converter.outputs.length === 1 ? converter.description : `To ${converter.outputs.map(formatName).join(', ')}`}
                  </p>
                </li>
              {/each}
            </ul>
          </section>
        {/each}
      </div>
    {/if}
  {:else}
    <section class={['stage', { busy }]} style:--fill={fill}>
      <h1 bind:this={heading} tabindex="-1">
        <span class="from">{kinds.length === 1 ? `.${kinds[0]}` : `${kinds.length} formats`}</span>
        {#if target}
          <span class="to">
            <small>{target.converter.tool ? '' : 'to'}</small>
            {target.converter.tool ? target.converter.name : `.${target.output}`}
          </span>
        {/if}
      </h1>

      <div class="status" role="status">
        {#if phase === 'upload'}
          <p>{sent < 1 ? `Uploading, ${Math.round(sent * 100)}%` : 'Checking the upload'}</p>
        {:else if phase === 'wait'}
          <p>
            {#if job?.status === 'queued'}
              {job.queue_position
                ? `Waiting for ${job.queue_position} other ${job.queue_position === 1 ? 'conversion' : 'conversions'}`
                : 'Next in line'}
            {:else}
              Converting, {Math.round((job?.progress ?? 0) * 100)}%
            {/if}
          </p>
        {:else if phase === 'done' && job}
          <p>
            Your download has started: {job.results.length === 1
              ? `${job.results[0]!.name}, ${formatSize(job.results[0]!.size)}`
              : `${job.results.length} files in one ZIP`}
          </p>
        {:else if phase === 'gone' && !error}
          <p>Finished. Nothing is left on the server.</p>
        {/if}
      </div>

      {#if busy}
        <button class="secondary" onclick={cancel}>Cancel</button>
      {:else if phase === 'done'}
        <div class="row">
          <button class="primary" onclick={download}>Download again</button>
          <button class="secondary" onclick={removeNow}>Delete now</button>
        </div>
        <p class="note">
          The result is deleted once it has arrived on your device, or after {catalog?.limits.result_minutes} minutes.
        </p>
      {:else if phase === 'gone'}
        <div class="row">
          <button class="primary" onclick={reset}>Convert something else</button>
          <button class="secondary" onclick={() => ((phase = 'choose'), (error = ''))}>Change options and repeat</button>
        </div>
      {/if}

      {#if failed.length && (phase === 'done' || phase === 'gone')}
        <ul class="failures">
          {#each failed as file, i (i)}<li><strong>{file.name}</strong> {file.error}</li>{/each}
        </ul>
      {/if}
      {#if error || (phase === 'choose' && problem)}<p class="problem" role="alert">{error || problem}</p>{/if}
    </section>

    {#if phase === 'choose'}
      <form class="work" onsubmit={convert}>
        {#if formats.length}
          <fieldset class="targets">
            <legend>Convert to</legend>
            {#each formats as t (t.converter.id + t.output)}
              <button type="button" aria-pressed={target?.converter === t.converter && target.output === t.output} onclick={() => choose(t)}>
                {formatName(t.output)}
              </button>
            {/each}
          </fieldset>
        {/if}
        {#if tools.length}
          <fieldset class="targets">
            <legend>{formats.length ? 'Or' : 'Choose'}</legend>
            {#each tools as t (t.converter.id)}
              <button type="button" aria-pressed={target?.converter === t.converter} onclick={() => choose(t)}>
                {t.converter.name}
              </button>
            {/each}
          </fieldset>
        {/if}

        {#if target && (options.length || (target.converter.tool && target.converter.outputs.length > 1))}
          <div class="options">
            {#if target.converter.tool && target.converter.outputs.length > 1}
              <fieldset class="field">
                <legend>Result</legend>
                <div class="segments">
                  {#each target.converter.outputs as output (output)}
                    <label>
                      <input
                        type="radio"
                        name="output"
                        checked={target.output === output}
                        onchange={() => choose({ converter: target!.converter, output })}
                      />
                      <span>{formatName(output)}</span>
                    </label>
                  {/each}
                </div>
              </fieldset>
            {/if}
            {#each options as option (target.converter.id + option.key)}
              <OptionField {option} bind:value={() => values[option.key] ?? null, (v) => (values[option.key] = v)} disabled={busy} />
            {/each}
          </div>
        {/if}

        <div class="files">
          <h2>{files.length === 1 ? '1 file' : `${files.length} files`}</h2>
          <ol>
            {#each files as file, i (file)}
              <li>
                <span class="name" title={file.name}>{file.name}</span>
                <span class="size">{formatSize(file.size)}</span>
                {#if target?.converter.combine && files.length > 1}
                  <button type="button" onclick={() => move(i, -1)} disabled={i === 0} aria-label="Move {file.name} up">Up</button>
                  <button type="button" onclick={() => move(i, 1)} disabled={i === files.length - 1} aria-label="Move {file.name} down">Down</button>
                {/if}
                <button type="button" onclick={() => setFiles(files.filter((f) => f !== file))} aria-label="Remove {file.name}">Remove</button>
              </li>
            {/each}
          </ol>
          <button type="button" class="secondary" onclick={() => browse()}>Add files</button>
        </div>

        <div class="submit">
          <button class="primary" disabled={!!problem || !target}>{action}</button>
        </div>
      </form>
    {/if}
  {/if}
</main>
