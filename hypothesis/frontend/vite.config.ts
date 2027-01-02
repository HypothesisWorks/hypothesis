import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import license from 'rollup-plugin-license'
import svgr from 'vite-plugin-svgr'

export default defineConfig(({ mode }) => {
  // The "browser" mode builds a dashboard which runs HypoFuzz itself, under
  // Pyodide. It's a static site rather than part of the Python package.
  const browser = mode === 'browser'
  const outDir = browser ? 'dist-browser' : '../src/hypothesis/extra/hypofuzz/frontend/dist'
  let alias = {
    // only bundle the worker which runs HypoFuzz when we're going to use it
    ...(browser ? {} : { './createWorker': './noWorker' }),
    'src': '/src/',
  }
  if (mode === 'profiling') {
    alias['react-dom$'] = 'react-dom/profiling'
    alias['scheduler/tracing'] = 'scheduler/tracing-profiling'
  }
  return {
    // a static site might be served from any path
    base: browser ? './' : '/',
    worker: {
      format: 'es',
    },
    plugins: [{
      name: 'warn-about-strict-mode',
      configureServer(server) {
        server.httpServer?.once('listening', () =>
          server.config.logger.warn(
            '\n  WARNING: the development server counts every report and observation twice.' +
            '\n  Use `npm run build` to see the real numbers.\n',
          ),
        )
      },
    }, react({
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
