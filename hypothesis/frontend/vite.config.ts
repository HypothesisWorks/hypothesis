import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import license from 'rollup-plugin-license'
import svgr from 'vite-plugin-svgr'

const outDir = '../src/hypothesis/extra/hypofuzz/frontend/dist'

export default defineConfig(({ mode }) => {
  let alias = {
    'src': '/src/',
  }
  if (mode === 'profiling') {
    alias['react-dom$'] = 'react-dom/profiling'
    alias['scheduler/tracing'] = 'scheduler/tracing-profiling'
  }
  return {
    plugins: [react({
      babel: {
        plugins: ['babel-plugin-react-compiler'],
      },
    }), svgr(),
    // we distribute the bundled dependencies, so include their license notices
    license({
      thirdParty: {
        output: `${outDir}/THIRD_PARTY_LICENSES.txt`,
      },
    })],
    resolve: {
      alias: alias,
    },
    // https://stackoverflow.com/a/79003101
    css: {
      preprocessorOptions: {
        scss: {
          api: 'modern-compiler'
        }
      }
    },
    build: {
      outDir: outDir,
      emptyOutDir: true,
      rollupOptions: {
        output: {
          manualChunks: {
            'react': ['react', 'react-dom', 'react-dom/client', 'react-router-dom'],
            'd3': ['d3'],
            'vendor': [
              '@fortawesome/react-fontawesome',
              '@fortawesome/free-solid-svg-icons',
              'highlight.js',
              'immutable',
            ]
          }
        }
      }
    }
  }
})
