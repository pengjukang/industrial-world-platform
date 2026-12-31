import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import fs from 'node:fs'
import path from 'node:path'

const MODELS_DIR = path.resolve(__dirname, '..', '..', 'assets', 'models')

export default defineConfig({
  plugins: [
    react(),
    {
      name: 'serve-forgeworld-models',
      configureServer(server) {
        server.middlewares.use('/models', (req, res, next) => {
          const cleanName = path.basename((req.url || '').split('?')[0])
          if (!cleanName) return next()
          const filePath = path.join(MODELS_DIR, cleanName)
          if (fs.existsSync(filePath) && fs.statSync(filePath).isFile()) {
            res.setHeader('Content-Type', 'model/gltf-binary')
            fs.createReadStream(filePath).pipe(res)
            return
          }
          next()
        })
      },
    },
  ],
  server: {
    port: 5174,
    host: true,
    fs: {
      allow: [path.resolve(__dirname, '..', '..')],
    },
  },
})
