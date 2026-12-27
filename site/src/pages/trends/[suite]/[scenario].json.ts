import type { APIRoute } from "astro";
import { latest, runs } from "@/lib/data";
import { history } from "@/lib/trend";

export function getStaticPaths() {
	return Object.keys(latest()?.scenarios ?? {}).map((path) => {
		const [suite, scenario] = path.split("/");
		return { params: { suite, scenario } };
	});
}

export const GET: APIRoute = ({ params }) =>
	new Response(JSON.stringify(history(runs(), `${params.suite}/${params.scenario}`)));
