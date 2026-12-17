import type { NextConfig } from "next";

// Версия веб-редактора не фиксирована: CadEditor выбирает установленную сборку под
// версию SolidCraft CLI, собравшей модель (src/lib/cad-editor.ts).
const matchVersion = ":version([0-9A-Za-z.+-]+)";
const passVersion = ":version";
const bundledEditor = `/cad-editor/solidcraft-web-${matchVersion}`;
const embeddedEditor = `/editor-runtime/${passVersion}`;

const nextConfig: NextConfig = {
  /* config options here */
  cacheComponents: true,
  partialPrefetching: true,
  experimental: {
    agentUpgrade: "security",
  },
  async redirects() {
    return [
      {
        source: `${bundledEditor}/index.html`,
        has: [{ type: "query", key: "embed", value: "editor" }],
        destination: `${embeddedEditor}/editor.html`,
        permanent: false,
      },
      {
        source: `${bundledEditor}/editor.html`,
        destination: `${embeddedEditor}/editor.html`,
        permanent: false,
      },
    ];
  },
  async rewrites() {
    // The bundle previously registered a worker under bundledEditor.
    return [{
      source: `/editor-runtime/${matchVersion}/:asset*`,
      destination: `/cad-editor/solidcraft-web-${passVersion}/:asset*`,
    }];
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
