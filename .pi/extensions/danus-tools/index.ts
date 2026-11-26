/** Bridge the existing role-gated Danus stdio MCP servers into Pi tools. */
import fs from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import type { Tool } from "@modelcontextprotocol/sdk/types.js";
import { Type } from "typebox";

export const TOOL_TIMEOUT_MS = 3_600_000;
export type DanusRole = "worker" | "verifier" | "main";
export type DanusProfile =
	| "worker_json"
	| "verifier_text"
	| "author_networked_text"
	| "main_interactive";

const PROFILES_BY_ROLE: Record<DanusRole, DanusProfile[]> = {
	worker: ["worker_json"],
	verifier: ["verifier_text", "author_networked_text"],
	main: ["main_interactive"],
};

const EXTENSION_DIR = path.dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = path.resolve(EXTENSION_DIR, "../../..");

type StringEnv = Record<string, string>;
type PiContent =
	| { type: "text"; text: string }
	| { type: "image"; data: string; mimeType: string };

type ToolCallEvent = {
	toolName?: string;
	input?: Record<string, unknown>;
};

type ToolCallDecision = { block: true; reason: string } | undefined;

type PiApi = {
	registerTool(tool: {
		name: string;
		label: string;
		description: string;
		promptSnippet?: string;
		parameters: ReturnType<typeof Type.Unsafe<Record<string, unknown>>>;
		execute(
			toolCallId: string,
			params: Record<string, unknown>,
			signal: AbortSignal | undefined,
		): Promise<{ content: PiContent[]; details: unknown }>;
	}): void;
	on(event: "session_shutdown", handler: () => Promise<void>): void;
	on(event: "tool_call", handler: (event: ToolCallEvent) => Promise<ToolCallDecision> | ToolCallDecision): void;
};

/**
 * Restrict built-in `read` for `DANUS_ROLE=verifier` to verifier contracts/skills,
 * project fact-graph/paper directories, and the global glossary. Blocks wandering
 * into `OPERATOR.md`, `config/*.env`, `auth.json`, repo source code, or host files.
 */
function isWithin(target: string, root: string): boolean {
	const rel = path.relative(root, target);
	return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
}

export function verifierReadGuard(
	event: ToolCallEvent,
	role: DanusRole,
	repoRoot: string = REPO_ROOT,
	env: NodeJS.ProcessEnv = process.env,
	cwd: string = process.cwd(),
): ToolCallDecision {
	if (role !== "verifier" || event.toolName !== "read") return undefined;
	const rawPath = event.input?.path;
	if (typeof rawPath !== "string" || !rawPath.trim()) return undefined;
	const resolved = path.resolve(cwd, rawPath.trim());
	const base = path.basename(resolved).toLowerCase();
	if (
		base === "operator.md" ||
		base === "auth.json" ||
		base.endsWith(".env") ||
		resolved.includes(`${path.sep}config${path.sep}`) ||
		resolved.includes(`${path.sep}runtime${path.sep}pi-agent${path.sep}`) ||
		resolved.includes(`${path.sep}.git${path.sep}`)
	) {
		return {
			block: true,
			reason:
				`Verifier read blocked for sensitive path '${rawPath}'. ` +
				"Only the verifier contract/skills, project fact_graph/ files, and danus/core/glossary_global.json are readable.",
		};
	}

	const allowedRoots = [
		path.resolve(repoRoot, "danus/verify/agent"),
		path.resolve(repoRoot, "agents/skills/verify"),
		path.resolve(repoRoot, "agents/contracts/verifier.md"),
		path.resolve(repoRoot, "runtime/projects"),
		path.resolve(repoRoot, "danus/core/glossary_global.json"),
	];
	if (env.VERIFY_AGENT_HOME) allowedRoots.push(path.resolve(env.VERIFY_AGENT_HOME));
	if (env.DANUS_AGENTS_ROOT) allowedRoots.push(path.resolve(env.DANUS_AGENTS_ROOT));

	if (allowedRoots.some((root) => isWithin(resolved, root))) return undefined;
	return {
		block: true,
		reason:
			`Verifier read blocked for path outside allowed verification scope ('${rawPath}'). ` +
			"Use the exact absolute paths provided in the prompt (project fact_graph/facts/<id>.md, " +
			"project fact_graph/glossary.json, or danus/core/glossary_global.json).",
	};
}

function resolveRealOrLexical(target: string): string {
	try {
		return fs.realpathSync(target);
	} catch {
		// Target may not exist yet (e.g. a new file being written); resolve its
		// nearest existing ancestor to catch symlinked parent directories.
		const parent = path.dirname(target);
		if (parent && parent !== target) {
			try {
				return path.join(fs.realpathSync(parent), path.basename(target));
			} catch {
				return target;
			}
		}
		return target;
	}
}

function isSensitiveDanusPath(resolved: string): boolean {
	const base = path.basename(resolved).toLowerCase();
	return (
		base === "operator.md" ||
		base === "auth.json" ||
		base === ".danus-initialized" ||
		base.endsWith(".env") ||
		resolved.includes(`${path.sep}config${path.sep}`) ||
		resolved.includes(`${path.sep}runtime${path.sep}pi-agent${path.sep}`) ||
		resolved.includes(`${path.sep}.git${path.sep}`)
	);
}

const WORKER_READONLY_FILES = new Set([
	"agents.md",
	"task.md",
	"problem.md",
	".role",
	".pid",
	".pid.lock",
	".stop",
	".status.json",
]);

/**
 * Enforce workspace and project boundaries for `DANUS_ROLE=worker` on built-in
 * `read`, `write`, and `edit` tools.
 *
 * - Blocks sensitive repo/host files (`OPERATOR.md`, `config/*.env`, `auth.json`,
 *   `.danus-initialized`, `.git/`) everywhere.
 * - Blocks sibling workers' homes and other projects.
 * - Confines `write`/`edit` strictly to the worker's own workspace (`cwd`) and
 *   protects read-only control/contract files (`AGENTS.md`, `TASK.md`,
 *   `PROBLEM.md`, `.role`, `.status.json`, etc.).
 * - Allows `read` only within the worker's own home, its project's `PROBLEM.md`
 *   and `fact_graph/`, worker contract/skills, and `glossary_global.json`.
 */
export function workerPathGuard(
	event: ToolCallEvent,
	role: DanusRole,
	repoRoot: string = REPO_ROOT,
	env: NodeJS.ProcessEnv = process.env,
	cwd: string = process.cwd(),
): ToolCallDecision {
	if (role !== "worker") return undefined;
	const tool = event.toolName;
	if (tool !== "read" && tool !== "write" && tool !== "edit") return undefined;
	const rawPath = event.input?.path ?? event.input?.file_path;
	if (typeof rawPath !== "string" || !rawPath.trim()) return undefined;

	const workerRoot = path.resolve(cwd);
	const workerReal = resolveRealOrLexical(workerRoot);
	const lexical = path.resolve(workerRoot, rawPath.trim());
	const real = resolveRealOrLexical(lexical);

	if (isSensitiveDanusPath(lexical) || isSensitiveDanusPath(real)) {
		return {
			block: true,
			reason:
				`Worker ${tool} blocked for sensitive path '${rawPath}'. ` +
				"Stay inside your worker workspace and use Danus MCP tools for shared project state.",
		};
	}

	const projectDir = env.DANUS_PROJECT_DIR
		? path.resolve(env.DANUS_PROJECT_DIR)
		: path.resolve(workerRoot, "..", "..");
	const projectReal = resolveRealOrLexical(projectDir);

	if (tool === "write" || tool === "edit") {
		if (!isWithin(lexical, workerRoot) || !isWithin(real, workerReal)) {
			return {
				block: true,
				reason:
					`Worker ${tool} blocked outside worker workspace ('${rawPath}'). ` +
					"Write only inside your own worker directory (prefer local_memory/ or local_memory/scratch/).",
			};
		}
		const relToWorker = path.relative(workerRoot, lexical);
		if (!relToWorker.includes(path.sep) && WORKER_READONLY_FILES.has(relToWorker.toLowerCase())) {
			return {
				block: true,
				reason:
					`Worker ${tool} blocked on read-only workspace control/contract file '${rawPath}'.`,
			};
		}
		return undefined;
	}

	// tool === "read": allow worker workspace, worker contract/skills, global
	// glossary, and this project's PROBLEM.md / fact_graph/. Block sibling
	// workers, other projects, global_memory raw files, and repo internals.
	const allowedReadRoots = [
		workerRoot,
		workerReal,
		path.resolve(projectDir, "PROBLEM.md"),
		path.resolve(projectReal, "PROBLEM.md"),
		path.resolve(projectDir, "fact_graph"),
		path.resolve(projectReal, "fact_graph"),
		path.resolve(repoRoot, "agents/contracts/worker.md"),
		path.resolve(repoRoot, "agents/skills/worker"),
		path.resolve(repoRoot, "danus/core/glossary_global.json"),
	];
	if (env.DANUS_WORKER_CONTRACT) allowedReadRoots.push(path.resolve(env.DANUS_WORKER_CONTRACT));
	if (env.DANUS_WORKER_SKILLS) allowedReadRoots.push(path.resolve(env.DANUS_WORKER_SKILLS));

	const allowed = allowedReadRoots.some((root) => isWithin(real, root));
	if (allowed) return undefined;
	return {
		block: true,
		reason:
			`Worker read blocked outside allowed scope ('${rawPath}'). ` +
			"Read TASK.md, PROBLEM.md, local_memory/, or worker skills; use gm_search / fact_search / fact_open for shared project state.",
	};
}

/**
 * Prevent built-in `read` from decoding binary `.pdf` streams as UTF-8 garbage
 * whenever Danus's bounded `read_paper_source` extractor is available.
 */
export function pdfReadGuard(event: ToolCallEvent, availableTools: ReadonlySet<string>): ToolCallDecision {
	if (event.toolName !== "read" || !availableTools.has("read_paper_source")) return undefined;
	const rawPath = event.input?.path;
	if (typeof rawPath !== "string" || !/\.pdf$/i.test(rawPath.trim())) return undefined;
	return {
		block: true,
		reason:
			"Pi's built-in `read` tool decodes PDF files as raw UTF-8 binary bytes. " +
			"Call `read_paper_source(local_path=..., query=...)` instead to extract PDF text cleanly.",
	};
}

export type ExecutionConfig = {
	role: DanusRole;
	profile: DanusProfile;
	env: StringEnv;
	python: string;
};

export type ServerSpec = {
	id: "gateway" | "write-paper" | "human-summary";
	module: string;
	env: StringEnv;
};

function stringEnvironment(env: NodeJS.ProcessEnv): StringEnv {
	return Object.fromEntries(
		Object.entries(env).filter((entry): entry is [string, string] => entry[1] !== undefined),
	);
}

function requireEnvironment(env: StringEnv, names: string[], role: DanusRole): void {
	const missing = names.filter((name) => !env[name]);
	if (missing.length) {
		throw new Error(`DANUS_ROLE=${role} requires ${missing.join(", ")}`);
	}
}

/** Fail closed unless both the role and matching execution profile are explicit. */
export function resolveExecutionConfig(source: NodeJS.ProcessEnv = process.env): ExecutionConfig {
	const env = stringEnvironment(source);
	const role = env.DANUS_ROLE as DanusRole | undefined;
	if (!role || !Object.hasOwn(PROFILES_BY_ROLE, role)) {
		throw new Error("danus-tools requires DANUS_ROLE=worker|verifier|main");
	}
	const expectedProfiles = PROFILES_BY_ROLE[role];
	if (!expectedProfiles.includes(env.DANUS_EXECUTION_PROFILE as DanusProfile)) {
		throw new Error(
			`DANUS_ROLE=${role} requires DANUS_EXECUTION_PROFILE=${expectedProfiles.join("|")}`,
		);
	}
	if (role === "worker") {
		requireEnvironment(
			env,
			["DANUS_PROJECT_DIR", "DANUS_AUTHOR", "DANUS_VERIFY_URL"],
			role,
		);
	}
	if (role === "main") requireEnvironment(env, ["DANUS_AGENTS_ROOT"], role);
	return {
		role,
		profile: env.DANUS_EXECUTION_PROFILE as DanusProfile,
		env,
		python: env.DANUS_PY || "python3",
	};
}

/** Select server processes without duplicating the Python gateway's tool table. */
export function serverSpecs(config: ExecutionConfig): ServerSpec[] {
	const common = { ...config.env };
	const gatewayEnv: StringEnv = {
		...common,
		DANUS_ROLE: config.role,
	};
	if (config.role === "main") gatewayEnv.DANUS_AUTHOR ||= "main_agent";
	const gateway: ServerSpec = {
		id: "gateway",
		module: "danus.gateway",
		env: gatewayEnv,
	};
	if (config.role !== "main") return [gateway];
	const mainEnv: StringEnv = {
		...gatewayEnv,
	};
	return [
		gateway,
		{
			id: "write-paper",
			module: "danus.write_paper",
			env: {
				...mainEnv,
				DANUS_WRITE_PAPER_SKILL_DIR:
					mainEnv.DANUS_WRITE_PAPER_SKILL_DIR || path.join(REPO_ROOT, "agents/skills/write-paper"),
			},
		},
		{
			id: "human-summary",
			module: "danus.human_summary",
			env: {
				...mainEnv,
				DANUS_HUMAN_SUMMARY_SKILL_DIR:
					mainEnv.DANUS_HUMAN_SUMMARY_SKILL_DIR || path.join(REPO_ROOT, "agents/skills/human-summary"),
			},
		},
	];
}

export function mapMcpContent(content: unknown): PiContent[] {
	if (!Array.isArray(content)) return [{ type: "text", text: JSON.stringify(content) }];
	const mapped: PiContent[] = [];
	for (const block of content) {
		if (!block || typeof block !== "object" || !("type" in block)) continue;
		if (block.type === "text" && "text" in block && typeof block.text === "string") {
			mapped.push({ type: "text", text: block.text });
		} else if (
			block.type === "image" &&
			"data" in block && typeof block.data === "string" &&
			"mimeType" in block && typeof block.mimeType === "string"
		) {
			mapped.push({ type: "image", data: block.data, mimeType: block.mimeType });
		} else {
			mapped.push({ type: "text", text: JSON.stringify(block) });
		}
	}
	return mapped.length ? mapped : [{ type: "text", text: "(empty MCP result)" }];
}

function resultErrorText(toolName: string, content: unknown): string {
	const text = mapMcpContent(content)
		.filter((block): block is { type: "text"; text: string } => block.type === "text")
		.map((block) => block.text)
		.join("\n");
	return `MCP tool ${toolName} failed${text ? `: ${text}` : ""}`;
}

class ServerConnection {
	readonly spec: ServerSpec;
	readonly python: string;
	private client: Client | undefined;
	private transport: StdioClientTransport | undefined;
	private connected = false;
	private closing = false;
	private stderrTail = "";

	constructor(spec: ServerSpec, python: string) {
		this.spec = spec;
		this.python = python;
	}

	get pid(): number | null {
		return this.transport?.pid ?? null;
	}

	private async connect(): Promise<Client> {
		if (this.client && this.connected) return this.client;
		await this.close();
		this.closing = false;
		this.stderrTail = "";
		const transport = new StdioClientTransport({
			command: this.python,
			args: ["-m", this.spec.module],
			env: this.spec.env,
			cwd: REPO_ROOT,
			stderr: "pipe",
		});
		transport.stderr?.on("data", (chunk) => {
			const text = String(chunk);
			this.stderrTail = (this.stderrTail + text).slice(-4096);
			process.stderr.write(`[danus-tools:${this.spec.id}] ${text}`);
		});
		const client = new Client({ name: `danus-pi-${this.spec.id}`, version: "0.1.0" });
		client.onclose = () => {
			if (!this.closing) this.connected = false;
		};
		this.transport = transport;
		this.client = client;
		try {
			await client.connect(transport);
			this.connected = true;
			return client;
		} catch (error) {
			await this.close();
			const suffix = this.stderrTail.trim() ? `; stderr: ${this.stderrTail.trim()}` : "";
			throw new Error(`failed to start MCP server ${this.spec.id}${suffix}`, { cause: error });
		}
	}

	async listTools(): Promise<Tool[]> {
		const client = await this.connect();
		const tools: Tool[] = [];
		let cursor: string | undefined;
		do {
			const page = await client.listTools(cursor ? { cursor } : undefined);
			tools.push(...page.tools);
			cursor = page.nextCursor;
		} while (cursor);
		return tools;
	}

	async callTool(name: string, args: Record<string, unknown>, signal?: AbortSignal): Promise<unknown> {
		const invoke = async () => {
			const client = await this.connect();
			return client.callTool(
				{ name, arguments: args },
				undefined,
				{ signal, timeout: TOOL_TIMEOUT_MS, maxTotalTimeout: TOOL_TIMEOUT_MS },
			);
		};
		try {
			return await invoke();
		} catch (error) {
			const message = error instanceof Error ? error.message : String(error);
			const connectionFailure = !this.connected || /closed|connection|transport|EPIPE/i.test(message);
			if (signal?.aborted || !connectionFailure) throw error;
			this.connected = false;
			// One reconnect for a server that died between discovery and this call.
			return invoke();
		}
	}

	async close(): Promise<void> {
		this.closing = true;
		const client = this.client;
		this.client = undefined;
		this.connected = false;
		this.transport = undefined;
		if (client) await client.close().catch(() => undefined);
	}
}

type DiscoveredTool = { tool: Tool; connection: ServerConnection };

export function assertUniqueTools(entries: Array<{ server: string; tools: Tool[] }>): void {
	const owners = new Map<string, string>();
	for (const entry of entries) {
		for (const tool of entry.tools) {
			const previous = owners.get(tool.name);
			if (previous) {
				throw new Error(`duplicate MCP tool ${tool.name} from ${previous} and ${entry.server}`);
			}
			owners.set(tool.name, entry.server);
		}
	}
}

export class DanusToolsBridge {
	readonly config: ExecutionConfig;
	private connections: ServerConnection[] = [];
	private tools = new Map<string, DiscoveredTool>();

	constructor(config: ExecutionConfig) {
		this.config = config;
	}

	async start(): Promise<void> {
		if (this.connections.length) return;
		const connections = serverSpecs(this.config).map(
			(spec) => new ServerConnection(spec, this.config.python),
		);
		try {
			const discovered: Array<{ server: string; tools: Tool[] }> = [];
			for (const connection of connections) {
				discovered.push({ server: connection.spec.id, tools: await connection.listTools() });
			}
			assertUniqueTools(discovered);
			for (let i = 0; i < connections.length; i += 1) {
				for (const tool of discovered[i].tools) {
					this.tools.set(tool.name, { tool, connection: connections[i] });
				}
			}
			this.connections = connections;
		} catch (error) {
			await Promise.all(connections.map((connection) => connection.close()));
			throw error;
		}
	}

	toolNames(): string[] {
		return [...this.tools.keys()].sort();
	}

	childPids(): number[] {
		return this.connections.map((connection) => connection.pid).filter((pid): pid is number => pid !== null);
	}

	async callTool(name: string, args: Record<string, unknown>, signal?: AbortSignal): Promise<unknown> {
		const entry = this.tools.get(name);
		if (!entry) throw new Error(`Danus tool is not available for role ${this.config.role}: ${name}`);
		const result = await entry.connection.callTool(name, args, signal) as {
			content?: unknown;
			isError?: boolean;
			structuredContent?: unknown;
		};
		if (result.isError) throw new Error(resultErrorText(name, result.content));
		return result;
	}

	register(pi: PiApi): void {
		for (const [name, entry] of this.tools) {
			const schema = (entry.tool.inputSchema || { type: "object", properties: {} }) as Parameters<typeof Type.Unsafe>[0];
			pi.registerTool({
				name,
				label: entry.tool.title || name,
				description: entry.tool.description || `Danus MCP tool ${name}`,
				promptSnippet: entry.tool.description || `Call Danus tool ${name}`,
				parameters: Type.Unsafe<Record<string, unknown>>(schema),
				execute: async (_toolCallId, params, signal) => {
					const result = await this.callTool(name, params, signal) as {
						content?: unknown;
						structuredContent?: unknown;
					};
					return {
						content: mapMcpContent(result.content),
						details: {
							server: entry.connection.spec.id,
							structuredContent: result.structuredContent,
						},
					};
				},
			});
		}
	}

	async close(): Promise<void> {
		const connections = this.connections;
		this.connections = [];
		this.tools.clear();
		await Promise.all(connections.map((connection) => connection.close()));
	}
}

export default async function danusTools(pi: PiApi): Promise<void> {
	const config = resolveExecutionConfig();
	const bridge = new DanusToolsBridge(config);
	try {
		await bridge.start();
		bridge.register(pi);
	} catch (error) {
		await bridge.close();
		throw error;
	}
	const available = new Set(bridge.toolNames());
	pi.on("tool_call", (event) =>
		verifierReadGuard(event, config.role) ??
		workerPathGuard(event, config.role, REPO_ROOT, config.env) ??
		pdfReadGuard(event, available),
	);
	pi.on("session_shutdown", async () => bridge.close());
}
