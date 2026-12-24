import type { Catalog, Category, Converter, Option, Value } from './api'

export interface Target {
  converter: Converter
  output: string
}

export const CATEGORIES: Record<Category, string> = {
  image: 'Images',
  audio: 'Audio',
  video: 'Video',
  document: 'Documents',
  pdf: 'PDF',
}

const LABELS: Record<string, string> = {
  webp: 'WebP', webm: 'WebM', md: 'Markdown', opus: 'Opus', jpg: 'JPG', html: 'HTML', txt: 'Text',
}
export const formatName = (ext: string) => LABELS[ext] ?? ext.toUpperCase()

export function extensionOf(name: string, catalog: Catalog): string {
  const dot = name.lastIndexOf('.')
  const ext = dot < 0 ? '' : name.slice(dot + 1).toLowerCase()
  return catalog.aliases[ext] ?? ext
}

/** Everything that can be done with all of these files together. */
export function targetsFor(exts: string[], catalog: Catalog): Target[] {
  if (!exts.length) return []
  return catalog.converters
    .filter((c) => exts.every((e) => c.inputs.includes(e)))
    .flatMap((converter) =>
      converter.outputs
        .filter((output) => converter.same_format || !exts.includes(output))
        .map((output) => ({ converter, output })),
    )
}

const FAVOURITES: Record<Category, string[]> = {
  image: ['jpg', 'webp'],
  audio: ['mp3', 'wav'],
  video: ['mp4'],
  document: ['pdf', 'docx'],
  pdf: ['docx'],
}

/** A likely wish: the most common format the files do not have yet. */
export function likelyTarget(targets: Target[], exts: string[]): Target | undefined {
  const plain = targets.filter((t) => !t.converter.tool)
  // A video can also be turned into audio, but that is rarely what is meant.
  const main = plain.find((t) => t.converter.category === 'video') ?? plain[0]
  if (!main) return targets[0]
  const wishes = FAVOURITES[main.converter.category]
  const same = plain.filter((t) => t.converter === main.converter)
  const wish = wishes.find((w) => !exts.includes(w) && same.some((t) => t.output === w)) ?? wishes[0]
  return same.find((t) => t.output === wish) ?? main
}

export function visibleOptions(target: Target, exts: string[], values: Record<string, Value>): Option[] {
  const applies = (o: Option) =>
    (!o.outputs || o.outputs.includes(target.output)) && (!o.inputs || o.inputs.some((i) => exts.includes(i)))
  return target.converter.options.filter((o) => {
    if (!applies(o)) return false
    if (!o.show_if) return true
    const { key, values: revealing } = o.show_if
    const parent = target.converter.options.find((p) => p.key === key)
    return !parent || !applies(parent) || revealing.includes(values[key] ?? parent.default)
  })
}

export function formatSize(bytes: number): string {
  if (bytes < 1000) return `${bytes} bytes`
  const units = ['KB', 'MB', 'GB']
  let n = bytes / 1000
  let i = 0
  while (n >= 999.5 && i < units.length - 1) {
    n /= 1000
    i++
  }
  return `${n < 10 ? n.toFixed(1) : Math.round(n)} ${units[i]}`
}
