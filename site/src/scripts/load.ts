// Fetches the files that charts and folds show.

/** Fetch a file, or say why not. */
export async function get(url: string | URL): Promise<Response> {
	const response = await fetch(url);
	if (!response.ok) throw new Error(`HTTP ${response.status}`);
	return response;
}

/** Keep what loaded, and forget what did not, so asking again retries. */
export function keep<T>(load: (key: string) => Promise<T>): (key: string) => Promise<T> {
	const held = new Map<string, Promise<T>>();
	return (key) => {
		let found = held.get(key);
		if (!found) {
			found = load(key);
			found.catch(() => held.delete(key));
			held.set(key, found);
		}
		return found;
	};
}

/** Say why something did not load. */
export const why = (error: unknown) => (error instanceof Error ? error.message : String(error));
