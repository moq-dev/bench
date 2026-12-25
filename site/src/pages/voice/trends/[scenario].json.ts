import type { APIRoute } from "astro";
import { latest, runs } from "@/lib/data";
import { history } from "@/lib/trend";

export function getStaticPaths() {
	return Object.keys(latest("voice")?.scenarios ?? {}).map((scenario) => ({ params: { scenario } }));
}

export const GET: APIRoute = ({ params }) =>
	new Response(JSON.stringify(history(runs("voice"), params.scenario ?? "")));
