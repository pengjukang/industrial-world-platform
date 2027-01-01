import { defineConfig, type Connect, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import fs from 'node:fs'
import path from 'node:path'

const REPO_ROOT = path.resolve(import.meta.dirname, '..', '..')
const MODELS_DIR = path.join(REPO_ROOT, 'assets', 'models')
// Models uploaded in the Studio; the hub saves them here.
const UPLOADS_DIR = process.env.FORGEWORLD_UPLOADS_DIR ?? path.join(REPO_ROOT, 'assets', 'uploads')

function decode(url: string): string {
  try {
    return decodeURIComponent(url)
  } catch {
    return '' // answered with "not found"
  }
}

/** Serves assets/models at /models and assets/uploads at /uploads, and copies the first into the build. */
function forgeworldModels(): Plugin {
  const serve = (folder: string): Connect.NextHandleFunction => (req, res) => {
    const name = path.basename(decode((req.url || '').split('?')[0]))
    const filePath = path.join(folder, name)
    if (!name || !fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
      res.statusCode = 404
      res.end('Model not found')
      return
    }
    res.setHeader('Content-Type', 'model/gltf-binary')
    fs.createReadStream(filePath).pipe(res)
  }
  const use = ({ middlewares }: { middlewares: Connect.Server }) => {
    middlewares.use('/models', serve(MODELS_DIR))
    middlewares.use('/uploads', serve(UPLOADS_DIR))
  }
  return {
    name: 'forgeworld-models',
    configureServer: use,
    configurePreviewServer: use,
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
          // Everything else goes where it is used: the chat's formulas and diagrams load when they are needed.
          if (/node_modules\/(react|react-dom|scheduler|lucide-react|@react-three)\//.test(id)) return 'vendor'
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
