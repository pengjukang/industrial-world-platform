import { defineConfig, type Connect, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import fs from 'node:fs'
import path from 'node:path'

const REPO_ROOT = path.resolve(import.meta.dirname, '..', '..')
const MODELS_DIR = path.join(REPO_ROOT, 'assets', 'models')

/** Serves assets/models at /models in development, and copies it into the build. */
function forgeworldModels(): Plugin {
  const serve: Connect.NextHandleFunction = (req, res) => {
    const name = path.basename((req.url || '').split('?')[0])
    const filePath = path.join(MODELS_DIR, name)
    if (!name || !fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
      res.statusCode = 404
      res.end('Model not found')
      return
    }
    res.setHeader('Content-Type', 'model/gltf-binary')
    fs.createReadStream(filePath).pipe(res)
  }
  return {
    name: 'forgeworld-models',
    configureServer: (server) => void server.middlewares.use('/models', serve),
    configurePreviewServer: (server) => void server.middlewares.use('/models', serve),
    generateBundle() {
      for (const name of fs.readdirSync(MODELS_DIR)) {
        if (!name.endsWith('.glb')) continue
        this.emitFile({
          type: 'asset',
          fileName: `models/${name}`,
          source: fs.readFileSync(path.join(MODELS_DIR, name)),
        })
      }
    },
  }
}

export default defineConfig({
  plugins: [react(), forgeworldModels()],
  build: {
    // three.js alone is over the default 500 kB limit.
    chunkSizeWarningLimit: 1000,
    rollupOptions: {
      output: {
        manualChunks: (id) => {
          if (/node_modules\/three\//.test(id)) return 'three'
          if (id.includes('node_modules')) return 'vendor'
        },
      },
    },
  },
  server: {
    port: 5174,
    // The hub and sim only accept this machine, so the Studio is local too.
    host: '127.0.0.1',
    fs: { allow: [REPO_ROOT] },
  },
})
