"use client";

import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";

import { API_URL, getCurrentPhotoBatch, USE_MOCKS } from "@/lib/api";
import { photoPlayback } from "@/lib/photo-playback";

function PhotoBatchWatcher() {
  useQuery({
    queryKey: ["current-photo-batch"],
    queryFn: getCurrentPhotoBatch,
    enabled: !USE_MOCKS,
    refetchInterval: 3_000,
    refetchIntervalInBackground: true,
  });
  return null;
}

export function QueryProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const lab = usePathname() === "/opencv";
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 30_000,
            retry: 1,
            refetchOnWindowFocus: false,
          },
        },
      })
  );

  useEffect(() => {
    if (USE_MOCKS || lab) return;

    const source = new EventSource(`${API_URL}/events/inspections`);
    const refresh = () => {
      void queryClient.invalidateQueries({ queryKey: ["stats"] });
      void queryClient.invalidateQueries({ queryKey: ["inspections"] });
      void queryClient.invalidateQueries({ queryKey: ["analytics"] });
    };
    const refreshBatch = () => {
      void queryClient.invalidateQueries({ queryKey: ["current-photo-batch"] });
    };
    const refreshLivePhoto = () => {
      void queryClient.invalidateQueries({ queryKey: ["shared-live-photo"] });
    };

    // Refresh after reconnect as well, since events can be missed offline.
    source.addEventListener("inspection-completed", refresh);
    source.addEventListener("open", refresh);
    source.addEventListener("photo-batch-updated", refreshBatch);
    source.addEventListener("photo-stage", (event) => {
      photoPlayback.receive({ cursor: event.lastEventId, reset: false, photos: [JSON.parse(event.data)] });
    });
    source.addEventListener("photo-reset", (event) => {
      photoPlayback.receive(JSON.parse(event.data));
    });
    source.addEventListener("open", refreshBatch);
    source.addEventListener("open", refreshLivePhoto);
    return () => source.close();
  }, [queryClient, lab]);

  return (
    <QueryClientProvider client={queryClient}>
      {!lab && <PhotoBatchWatcher />}
      {children}
    </QueryClientProvider>
  );
}
