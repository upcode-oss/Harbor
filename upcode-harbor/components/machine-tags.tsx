"use client"

import { useId, useState } from "react"
import { Plus, Tags, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { MachineTag, tagIdentity } from "@/lib/machine-tags"

const DEFAULT_COLOR = "#3b82f6"
const COLORS = ["#3b82f6", "#22c55e", "#eab308", "#f97316", "#ef4444", "#a855f7", "#ec4899", "#64748b"]

function TagBadge({ tag }: { tag: MachineTag }) {
  // Choose foreground by relative luminance, including user-selected colors.
  const rgb = [1, 3, 5].map((offset) => {
    const value = parseInt(tag.color.slice(offset, offset + 2), 16) / 255
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
  })
  const luminance = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
  return (
    <span
      className="inline-flex max-w-48 items-center rounded-full px-2 py-0.5 text-xs font-medium"
      style={{ backgroundColor: tag.color, color: luminance > 0.179 ? "#000000" : "#ffffff" }}
      title={tag.name}
    >
      <span className="truncate">{tag.name}</span>
    </span>
  )
}

export function MachineTagFilter({ tags, value, onChange }: {
  tags: MachineTag[]
  value: string
  onChange: (value: string) => void
}) {
  const missingSelection = value !== "all" && value !== "untagged" && !tags.some((tag) => tagIdentity(tag) === value)
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className="w-48" aria-label="Filter by tag">
        <Tags className="mr-2 h-4 w-4 shrink-0" />
        <SelectValue placeholder="All tags" />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">All tags</SelectItem>
        <SelectItem value="untagged">Without tags</SelectItem>
        {missingSelection && <SelectItem value={value}>Selected tag (no matches)</SelectItem>}
        {tags.map((tag) => (
          <SelectItem key={tagIdentity(tag)} value={tagIdentity(tag)}><TagBadge tag={tag} /></SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

export function MachineTags({ name, tags = [], availableTags = [], onSave }: {
  name: string
  tags?: MachineTag[]
  availableTags?: MachineTag[]
  onSave: (tags: MachineTag[]) => Promise<void>
}) {
  const id = useId()
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<MachineTag[]>([])
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const changeOpen = (next: boolean) => {
    if (saving) return
    if (next) {
      setDraft(tags.length ? tags.map((tag) => ({ ...tag })) : [{ name: "", color: DEFAULT_COLOR }])
      setError(null)
    }
    setOpen(next)
  }

  const updateTag = (index: number, change: Partial<MachineTag>) => {
    setDraft((previous) => previous.map((tag, i) => i === index ? { ...tag, ...change } : tag))
  }

  const save = async () => {
    const normalized = draft.map((tag) => ({ name: tag.name.trim(), color: tag.color }))
    if (normalized.some((tag) => !tag.name)) {
      setError("Enter text for every tag or remove the empty tag.")
      return
    }
    if (new Set(normalized.map(tagIdentity)).size !== normalized.length) {
      setError("Each text and color combination can only be added once.")
      return
    }
    setSaving(true)
    setError(null)
    try {
      await onSave(normalized)
      setOpen(false)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to save tags.")
    } finally {
      setSaving(false)
    }
  }

  const suggestions = availableTags.filter((tag) => !draft.some((item) => tagIdentity(item) === tagIdentity(tag)))

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {tags.map((tag) => <TagBadge key={tagIdentity(tag)} tag={tag} />)}
      <Dialog open={open} onOpenChange={changeOpen}>
        <DialogTrigger asChild>
          <Button variant="ghost" size="sm" className="h-7 gap-1 px-2 text-xs" aria-label={`Edit tags for ${name}`} title="Edit tags">
            <Tags className="h-3.5 w-3.5" />
            {tags.length === 0 && <span>Add tags</span>}
          </Button>
        </DialogTrigger>
        <DialogContent className="max-h-[85vh] overflow-y-auto" showCloseButton={!saving}>
          <DialogHeader>
            <DialogTitle>Tags for {name}</DialogTitle>
            <DialogDescription>Add a short note and choose a color. Tags are saved with this machine.</DialogDescription>
          </DialogHeader>
          <form onSubmit={(event) => { event.preventDefault(); void save() }} className="space-y-4">
            <fieldset disabled={saving} className="space-y-3">
              <legend className="sr-only">Machine tags</legend>
              {draft.length === 0 && <p className="text-sm text-muted-foreground">No tags. Save to remove all tags from this machine.</p>}
              {draft.map((tag, index) => (
                <div key={index} className="space-y-2 rounded-lg border p-3">
                  <Label htmlFor={`${id}-text-${index}`}>Tag text</Label>
                  <div className="flex items-center gap-2">
                    <input
                      type="color"
                      value={tag.color}
                      onChange={(event) => updateTag(index, { color: event.target.value })}
                      className="h-9 w-10 shrink-0 cursor-pointer rounded border bg-background p-1"
                      aria-label={`Color for tag ${index + 1}`}
                    />
                    <Input id={`${id}-text-${index}`} value={tag.name} maxLength={80} required placeholder="e.g. Production or Needs update" onChange={(event) => updateTag(index, { name: event.target.value })} />
                    <Button type="button" variant="ghost" size="icon" aria-label={`Remove tag ${index + 1}`} onClick={() => setDraft((previous) => previous.filter((_, i) => i !== index))}>
                      <X className="h-4 w-4" />
                    </Button>
                  </div>
                  <div className="flex gap-2" role="group" aria-label={`Preset colors for tag ${index + 1}`}>
                    {COLORS.map((color) => (
                      <button key={color} type="button" className={`h-5 w-5 rounded-full border border-black/10 ${tag.color === color ? "ring-2 ring-ring ring-offset-2 ring-offset-background" : ""}`} style={{ backgroundColor: color }} aria-label={`Use color ${color}`} aria-pressed={tag.color === color} onClick={() => updateTag(index, { color })} />
                    ))}
                  </div>
                </div>
              ))}
              <Button type="button" variant="outline" size="sm" disabled={draft.length >= 20} onClick={() => setDraft((previous) => [...previous, { name: "", color: DEFAULT_COLOR }])}>
                <Plus className="mr-1 h-4 w-4" /> Add tag
              </Button>
              {suggestions.length > 0 && draft.length < 20 && (
                <div className="space-y-2">
                  <p className="text-xs text-muted-foreground">Reuse an existing tag</p>
                  <div className="flex max-h-28 flex-wrap gap-2 overflow-y-auto">
                    {suggestions.map((tag) => (
                      <button key={tagIdentity(tag)} type="button" className="rounded-full focus-visible:outline-2 focus-visible:outline-ring" aria-label={`Add existing tag ${tag.name}`} onClick={() => setDraft((previous) => [...previous.filter((item) => item.name.trim()), { ...tag }])}>
                        <TagBadge tag={tag} />
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </fieldset>
            {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" disabled={saving} onClick={() => changeOpen(false)}>Cancel</Button>
              <Button type="submit" disabled={saving}>{saving ? "Saving…" : "Save tags"}</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  )
}
