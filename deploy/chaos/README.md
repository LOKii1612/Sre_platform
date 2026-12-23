# deploy/chaos/ — fault injection for the PVC-pressure slice (Step 3c)

The detector needs real signals. We stage the storage-exhaustion incident and then run the detector.

## Inject / remove (Chaos Mesh IOChaos — the plan-aligned injector, ADR-0003)
```powershell
kubectl apply  -f deploy/chaos/pvc-enospc-iochaos.yaml    # writes to /data fail with ENOSPC (errno 28)
kubectl delete -f deploy/chaos/pvc-enospc-iochaos.yaml    # stop (also auto-recovers after 15m)
```
Then run the detector:
```powershell
$env:PYTHONPATH="src"; python -m agent.run_real_loop
```
Expected: a grounded Decision citing a restart Finding + an ENOSPC Finding, proposing `rb-expand-pvc`.

## Known caveat: IOChaos does not reliably SUSTAIN on minikube + containerd
IOChaos crashes the app once (you get a real ENOSPC + one restart — enough for the detector to fire and
be demonstrated), but its FUSE injection does not reliably re-attach to the re-created container, so the
app stops crash-looping after the first restart. This is a Chaos-Mesh-on-containerd limitation, not a
detector bug. The restart Finding ages out of the 10m window ~10 min after the single restart; the
ENOSPC Finding persists until the pod is deleted.

### Reliable alternative (for a sustained, repeatable fault)
A capacity-enforced tmpfs fills for real and ENOSPCs deterministically. Trigger it by filling the app's
volume past a small cap, e.g. (when the workload mounts a sized tmpfs):
```powershell
$pod = kubectl -n demo get pod -l app=pvc-app -o jsonpath='{.items[0].metadata.name}'
kubectl -n demo exec $pod -- sh -c 'dd if=/dev/zero of=/data/ballast bs=1M count=999 2>/dev/null; true'
```
This is the honest "fill the volume" fault; it is the recommended path once the slice moves to a sized
volume (and on the real cluster, a capacity-enforced CSI PVC makes `pvc_used_ratio` light up too).

## Chaos Mesh dashboard (optional)
```powershell
kubectl -n chaos-mesh port-forward svc/chaos-dashboard 2333:2333   # http://localhost:2333 (token-gated)
```
