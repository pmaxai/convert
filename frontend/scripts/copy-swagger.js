// The API reference must not load anything from other servers, so Swagger UI is served from here.
import { cpSync, mkdirSync, writeFileSync } from 'node:fs'

const from = 'node_modules/swagger-ui-dist'
const to = 'public/swagger'
mkdirSync(to, { recursive: true })
for (const file of ['swagger-ui.css', 'swagger-ui-bundle.js', 'LICENSE']) cpSync(`${from}/${file}`, `${to}/${file}`)
writeFileSync(
  `${to}/start.js`,
  "SwaggerUIBundle({ url: '/api/openapi.json', dom_id: '#ui', defaultModelsExpandDepth: -1, validatorUrl: null })\n",
)
