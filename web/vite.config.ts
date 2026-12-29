import { defineConfig } from 'vite'

// Serve a fixed set of files from memory. No general filesystem route.
export default defineConfig({
  build: {
    rollupOptions: {
      output: {
        entryFileNames: 'console.js',
        assetFileNames: '[name][extname]',
      },
    },
  },
})
