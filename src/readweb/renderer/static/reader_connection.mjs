export function reconnectDelay(attempt) {
  return Math.min(10000, 650 * 2 ** attempt);
}

export async function terminalEventStreamStatus(url, request = fetch) {
  try {
    const { status } = await request(url, {
      method: "HEAD", cache: "no-store", signal: AbortSignal.timeout(2500),
    });
    return [401, 403, 404].includes(status) ? status : null;
  } catch {
    return null;
  }
}
