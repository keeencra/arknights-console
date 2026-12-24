import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Match the isolated demo by default. Never fall back to the normal server on 8765.
const explicitPort = process.env.ARK_CONSOLE_DEV_PORT
const devPort = Number(explicitPort || 8766)
if (!Number.isInteger(devPort) || devPort < 1 || devPort > 65535) {
  throw new Error('ARK_CONSOLE_DEV_PORT 应为测试后台实际使用的本机端口。')
}

export default defineConfig(({ mode }) => ({
  define: { __LOCAL_EDITION__: JSON.stringify(mode === 'production') },
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: `http://127.0.0.1:${devPort}`,
        headers: explicitPort ? {} : { 'X-Ark-Console-Demo-Only': '1' },
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: '../server/static',
    emptyOutDir: true,
  },
}))
