/// <reference types="vite-plugin-svgr/client" />
/// <reference types="vite/types/importMeta.d.ts" />

declare module "*.py?raw" {
  const source: string
  export default source
}
