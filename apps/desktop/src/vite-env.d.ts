/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_SPLICE_URL?: string;
  readonly VITE_SPLICE_TOKEN?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
