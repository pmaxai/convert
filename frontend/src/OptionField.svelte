<script lang="ts">
  import type { Option, Value } from './api'

  let { option, value = $bindable(), disabled }: { option: Option; value: Value; disabled: boolean } = $props()
  const id = $derived(`option-${option.key}`)
  const helpId = $derived(option.help ? `${id}-help` : undefined)
  const segmented = $derived(option.type === 'select' && (option.choices?.length ?? 0) <= 4)
  const slider = $derived(option.type === 'int' && option.unit === '%' && option.max === 100)
</script>

{#if option.type === 'bool'}
  <div class="field check">
    <input type="checkbox" {id} {disabled} aria-describedby={helpId} bind:checked={() => value === true, (v) => (value = v)} />
    <label for={id}>{option.label}</label>
    {#if option.help}<p class="help" id={helpId}>{option.help}</p>{/if}
  </div>
{:else if segmented}
  <fieldset class="field" {disabled} aria-describedby={helpId}>
    <legend>{option.label}</legend>
    <div class="segments">
      {#each option.choices ?? [] as choice (choice.value)}
        <label>
          <input type="radio" name={id} value={choice.value} bind:group={value} />
          <span>{choice.label}</span>
        </label>
      {/each}
    </div>
    {#if option.help}<p class="help" id={helpId}>{option.help}</p>{/if}
  </fieldset>
{:else}
  <div class="field">
    <label for={id}>{option.label}</label>
    {#if option.type === 'select'}
      <select {id} {disabled} aria-describedby={helpId} bind:value>
        {#each option.choices ?? [] as choice (choice.value)}
          <option value={choice.value}>{choice.label}</option>
        {/each}
      </select>
    {:else if option.type === 'color'}
      <input type="color" {id} {disabled} bind:value />
    {:else if option.type === 'int' || option.type === 'float'}
      <div class="number">
        {#if slider}
          <input type="range" min={option.min} max={option.max} {disabled} aria-label={option.label} bind:value />
        {/if}
        <input
          type="number"
          {id}
          {disabled}
          aria-describedby={helpId}
          min={option.min}
          max={option.max}
          step={option.type === 'float' ? 'any' : 1}
          required={option.default !== null}
          placeholder={option.default === null ? 'auto' : undefined}
          bind:value
        />
        {#if option.unit}<span>{option.unit}</span>{/if}
      </div>
    {:else}
      <input
        type="text"
        {id}
        {disabled}
        aria-describedby={helpId}
        autocomplete="off"
        inputmode={option.type === 'time' ? 'text' : undefined}
        pattern={option.type === 'time' ? '(\\d{1,2}:){0,2}\\d{1,6}(\\.\\d{1,3})?' : '[\\d\\s,\\-]+'}
        bind:value
      />
    {/if}
    {#if option.help}<p class="help" id={helpId}>{option.help}</p>{/if}
  </div>
{/if}
