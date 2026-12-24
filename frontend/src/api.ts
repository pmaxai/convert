export type Value = string | number | boolean | null

export interface Option {
  key: string
  label: string
  type: 'int' | 'float' | 'bool' | 'select' | 'color' | 'time' | 'pages'
  default: Value
  min?: number
  max?: number
  unit?: string
  help?: string
  choices?: { value: string; label: string }[]
  inputs?: string[]
  outputs?: string[]
  show_if?: { key: string; values: Value[] }
}

export type Category = 'image' | 'audio' | 'video' | 'document' | 'pdf'

export interface Converter {
  id: string
  category: Category
  name: string
  description: string
  inputs: string[]
  outputs: string[]
  tool: boolean
  combine: boolean
  min_files: number
  same_format: boolean
  options: Option[]
}

export interface Catalog {
  converters: Converter[]
  aliases: Record<string, string>
  limits: { file_mb: number; job_mb: number; files: number; result_minutes: number }
}

export interface Job {
  id: string
  status: 'uploading' | 'queued' | 'running' | 'done' | 'failed'
  progress: number
  queue_position?: number
  expires_in?: number
  files: { name: string; error: string | null }[]
  results: { index: number; name: string; size: number }[]
  error: string | null
}

const BASE = '/api/web'
const HEADERS = { 'X-Requested-With': 'plainconvert' }
const OFFLINE = 'The server cannot be reached. Check your connection and try again.'

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status = 0,
  ) {
    super(message)
  }
}

function explain(status: number, body: unknown): ApiError {
  const detail = (body as { detail?: unknown } | null)?.detail
  if (typeof detail === 'string') return new ApiError(detail, status)
  if (status === 413) return new ApiError('These files are larger than the server accepts.', status)
  return new ApiError('The server could not handle this request. Try again in a moment.', status)
}

async function get<T>(path: string): Promise<T> {
  let response: Response
  try {
    response = await fetch(BASE + path)
  } catch {
    throw new ApiError(OFFLINE)
  }
  const body = await response.json().catch(() => null)
  if (!response.ok || body === null) throw explain(response.status, body)
  return body as T
}

export const loadCatalog = () => get<Catalog>('/converters')
export const loadJob = (id: string) => get<Job>(`/jobs/${id}`)
export const downloadUrl = (id: string) => `${BASE}/jobs/${id}/download`

/** `keepalive` lets the request finish even when the page is being closed. */
export const deleteJob = (id: string) =>
  fetch(`${BASE}/jobs/${id}`, { method: 'DELETE', headers: HEADERS, keepalive: true }).catch(() => {})

/** Uses XMLHttpRequest because fetch does not report upload progress. */
export function upload(
  files: File[],
  converter: string,
  output: string,
  options: Record<string, Value>,
  onProgress: (sent: number) => void,
  signal: AbortSignal,
): Promise<Job> {
  const form = new FormData()
  form.set('converter', converter)
  form.set('output', output)
  form.set('options', JSON.stringify(options))
  for (const file of files) form.append('files', file)
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    request.open('POST', BASE + '/jobs')
    for (const [name, value] of Object.entries(HEADERS)) request.setRequestHeader(name, value)
    request.responseType = 'json'
    request.upload.onprogress = (e) => onProgress(e.lengthComputable ? e.loaded / e.total : 0)
    request.onload = () =>
      request.status === 202 && request.response
        ? resolve(request.response as Job)
        : reject(explain(request.status, request.response))
    request.onerror = () => reject(new ApiError(OFFLINE))
    request.onabort = () => reject(new DOMException('Cancelled', 'AbortError'))
    signal.addEventListener('abort', () => request.abort())
    request.send(form)
  })
}
