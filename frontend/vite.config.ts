import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The UI must run on exactly http://localhost:5173: Keycloak (redirect URI) and the API
// (CORS) only trust that address.
export default defineConfig({
  plugins: [react()],
  server: { host: "localhost", port: 5173, strictPort: true },
  preview: { host: "localhost", port: 5173, strictPort: true },
});
