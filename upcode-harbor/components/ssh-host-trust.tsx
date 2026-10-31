"use client"

import { useState } from "react"
import { ShieldCheck } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { apiUrl, getJsonHeaders } from "@/lib/api"
import type { SSHHostTrustRequest } from "@/lib/generated-api-types"

interface HostKey extends SSHHostTrustRequest {
  fingerprint: string
}

export function SSHHostTrust({ host, port = 22 }: { host: string; port?: number }) {
  const [open, setOpen] = useState(false)
  const [key, setKey] = useState<HostKey | null>(null)
  const [verified, setVerified] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")

  const inspect = async () => {
    setBusy(true)
    setError("")
    setKey(null)
    setVerified(false)
    try {
      const response = await fetch(apiUrl("/ssh-keys/host-key"), { method: "POST", headers: getJsonHeaders(), body: JSON.stringify({ host, port }) })
      if (!response.ok) throw new Error("Unable to read the server's SSH host key.")
      setKey(await response.json())
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to read host key.")
    } finally { setBusy(false) }
  }

  const approve = async () => {
    if (!key || !verified || key.host !== host || key.port !== port) return
    setBusy(true)
    setError("")
    try {
      const response = await fetch(apiUrl("/ssh-keys/known-hosts"), { method: "PUT", headers: getJsonHeaders(), body: JSON.stringify(key) })
      if (!response.ok) throw new Error("Unable to save the trusted host key.")
      setOpen(false)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to trust host key.")
    } finally { setBusy(false) }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (busy) return; setOpen(next); setKey(null); setVerified(false); setError("") }}>
      <DialogTrigger asChild>
        <Button type="button" variant="outline" size="sm" disabled={!host}><ShieldCheck className="mr-2 h-4 w-4" />Verify SSH server</Button>
      </DialogTrigger>
      <DialogContent showCloseButton={!busy}>
        <DialogHeader>
          <DialogTitle>Verify SSH server identity</DialogTitle>
          <DialogDescription>Backups connect only to trusted server keys. Compare this fingerprint with the one supplied by your server administrator or hosting provider.</DialogDescription>
        </DialogHeader>
        <p className="break-all text-sm">{host}:{port}</p>
        <Button type="button" variant="outline" disabled={busy} onClick={inspect}>{busy ? "Working…" : "Read fingerprint"}</Button>
        {key && <>
          <code className="break-all rounded border p-3 text-sm">{key.fingerprint}</code>
          <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={verified} disabled={busy} onChange={(event) => setVerified(event.target.checked)} />I verified this fingerprint using a trusted source.</label>
          <Button type="button" disabled={!verified || busy || key.host !== host || key.port !== port} onClick={approve}>Trust this server key</Button>
        </>}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      </DialogContent>
    </Dialog>
  )
}
