import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { resolve } from 'path';

// Hai trang vào (mentor, student) dùng chung code trong src/common. Build ra thẳng thư mục mà máy chủ Python phục vụ.
export default defineConfig({
  plugins: [react(), {
    name: 'spa-dev-fallback',                      // dev: /mentor/... -> mentor.html (giống máy chủ Python)
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        const m = /^\/(mentor|student)(\/|$)/.exec(req.url || '');
        if (m && !/\.\w+(\?|$)/.test(req.url)) req.url = `/${m[1]}.html`;
        next();
      });
    },
  }],
  build: {
    outDir: resolve(__dirname, '../study_agent/web_static'),
    emptyOutDir: true,
    rollupOptions: { input: { mentor: resolve(__dirname, 'mentor.html'), student: resolve(__dirname, 'student.html') } },
  },
  server: { proxy: { '/api': 'http://127.0.0.1:8080' } },
  test: { environment: 'jsdom', globals: true, setupFiles: ['./src/test-setup.js'] },
});
