import { apiUrl, getJsonHeaders } from "@/lib/api"
import type { MachineTag, MachineTagsUpdate } from "@/lib/generated-api-types"

export type { MachineTag }

export function tagIdentity(tag: MachineTag): string {
  return JSON.stringify([tag.name.toLowerCase(), tag.color.toLowerCase()])
}

export function uniqueMachineTags(machines: { tags?: MachineTag[] }[]): MachineTag[] {
  const tags = new Map<string, MachineTag>()
  for (const machine of machines) {
    for (const tag of machine.tags ?? []) tags.set(tagIdentity(tag), tag)
  }
  return [...tags.values()].sort((a, b) => a.name.localeCompare(b.name) || a.color.localeCompare(b.color))
}

export function matchesTagFilter(tags: MachineTag[] | undefined, filter: string): boolean {
  if (filter === "all") return true
  if (filter === "untagged") return !tags?.length
  return (tags ?? []).some((tag) => tagIdentity(tag) === filter)
}

export async function saveMachineTags(path: string, tags: MachineTag[]): Promise<MachineTag[]> {
  const payload: MachineTagsUpdate = { tags }
  const response = await fetch(apiUrl(path), {
    method: "PUT",
    credentials: "include",
    headers: getJsonHeaders(),
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new Error(typeof data?.detail === "string" ? data.detail : "Unable to save tags. Please try again.")
  }
  const data: MachineTagsUpdate = await response.json()
  return data.tags
}
