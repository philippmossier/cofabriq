import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import { ApiError } from "./lib/api-fetch";
import { takeTokenFromUrl } from "./lib/token";
import { router } from "./router";

takeTokenFromUrl(); // before the router reads the URL

// Read-only data that only changes when a run finishes: no refetch on focus.
// A 4xx is the server's answer (no such run, refused): asked again, it says the
// same. A network error or a 5xx gets one more try.
const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: (count, error) => count < 1 && !(error instanceof ApiError && error.status < 500),
    },
  },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
