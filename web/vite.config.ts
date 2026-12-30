import { defineConfig } from 'vite'

// Serve a fixed set of files from memory. No general filesystem route.
export default defineConfig(({ mode }) => ({
  plugins:
    mode === 'buckyos'
      ? [
          {
            name: 'buckyos-entry',
            transformIndexHtml: {
              order: 'pre' as const,
              handler: (html: string) =>
                html.replace('/src/main.tsx', '/src/remote.tsx').replace('本机控制台', '节点管理'),
            },
          },
        ]
      : [],
  build: {
    outDir: mode === 'buckyos' ? 'dist-buckyos' : 'dist',
    rollupOptions: {
      output: {
        entryFileNames: 'console.js',
        assetFileNames: '[name][extname]',
      },
    },
  },
}))
