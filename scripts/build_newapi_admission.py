"""Build a small, pinned NewAPI overlay for the isolated test gateway.

Local invocation: uv run --offline --python .venv/bin/python python this_file.py
--archive /path/to/pinned-source.tar.gz --go /path/to/go --work-dir runtime-test/...
Only the supplied build directory is written. Production services are not accessed.
"""
import argparse
import hashlib
import json
from pathlib import Path
import os
import shutil
import subprocess
import tarfile


COMMIT = 'c9c6da2786b6a0912215127e78e28fbc6650c85f'
ARCHIVE_SHA256 = 'de8ce65cbfaf9f72bd77f44d693710f58b972d8cec52fe28794477bcb255dacd'
REPO = Path(__file__).resolve().parents[1]


def replace(path, old, new):
    source = path.read_text()
    if new in source:
        return
    if source.count(old) != 1:
        raise ValueError(f'Pinned source mismatch: {path.name}')
    path.write_text(source.replace(old, new))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--go', type=Path, required=True)
    parser.add_argument('--work-dir', type=Path, required=True)
    args = parser.parse_args()
    if hashlib.sha256(args.archive.read_bytes()).hexdigest() != ARCHIVE_SHA256:
        parser.error('Expected the immutable official rc.51 source archive')
    work = args.work_dir.resolve()
    source = work / 'source'
    marker = work / 'source-commit'
    if not source.exists():
        work.mkdir(parents=True, exist_ok=True)
        source.mkdir()
        with tarfile.open(args.archive) as archive:
            for member in archive.getmembers():
                member.name = '/'.join(member.name.split('/')[1:])
                if member.name:
                    archive.extract(member, source, filter='data')
        marker.write_text(COMMIT)
    if marker.read_text() != COMMIT:
        parser.error('Refuse a build directory from another source revision')
    with tarfile.open(args.archive) as archive:
        for member in archive.getmembers():
            relative = '/'.join(member.name.split('/')[1:])
            if relative in {'main.go','router/api-router.go','controller/relay.go','relay/helper/price.go'}:
                (source/relative).write_bytes(archive.extractfile(member).read())
    overlay = REPO / 'gateway/newapi-admission/overlay'
    shutil.copytree(overlay, source, dirs_exist_ok=True)
    replace(source / 'main.go', '\tmodel.InitOptionMap()\n',
            '\tmodel.InitOptionMap()\n\tif err := controller.InitMilvlgAdmission(); err != nil { return err }\n'
            '\tif err := controller.InitMilvlgCostBridge(); err != nil { return err }\n')
    replace(source / 'router/api-router.go', '\t\toptionRoute.Use(middleware.RootAuth())\n',
            '\t\toptionRoute.Use(middleware.RootAuth())\n'
            '\t\toptionRoute.GET("/milvlg_admission", controller.GetMilvlgAdmission)\n'
            '\t\toptionRoute.PUT("/milvlg_admission", controller.UpdateMilvlgAdmission)\n'
            '\t\toptionRoute.GET("/milvlg_cost_bridge", controller.GetMilvlgCostBridge)\n'
            '\t\toptionRoute.PUT("/milvlg_cost_bridge", controller.UpdateMilvlgCostBridge)\n')
    price = source / 'relay/helper/price.go'
    for signature in (
        'func ModelPriceHelper(c *gin.Context, info *relaycommon.RelayInfo, promptTokens int, meta *types.TokenCountMeta) (hosttypes.PriceData, error) {',
        'func ModelPriceHelperPerCall(c *gin.Context, info *relaycommon.RelayInfo) (hosttypes.PriceData, error) {',
    ):
        replace(price, signature, signature + '\n\tif c.GetBool("milvlg_internal_cost") {\n'
                '\t\tdata := hosttypes.PriceData{FreeModel: true, GroupRatioInfo: HandleGroupRatio(c, info)}\n'
                '\t\tinfo.PriceData = data\n\t\treturn data, nil\n\t}\n')
    relay = source / 'controller/relay.go'
    replace(relay, '\t\tservice.AppendUsedChannel(c, channel.Id)\n\t\tif billingErr := service.PrepareTieredBillingForSelectedGroup(c, relayInfo); billingErr != nil {',
            '\t\tchannel, releaseAdmission, admissionErr := acquireMilvlgAdmission(c, relayInfo, channel)\n'
            '\t\tif admissionErr != nil { newAPIError = admissionErr; break }\n'
            '\t\tadmissionPreparationFailed := false\n'
            '\t\tfunc() {\n\t\tdefer releaseAdmission()\n'
            '\t\tservice.AppendUsedChannel(c, channel.Id)\n\t\tif billingErr := service.PrepareTieredBillingForSelectedGroup(c, relayInfo); billingErr != nil {')
    replace(relay, '\t\t\tnewAPIError = billingErr\n\t\t\tbreak\n',
            '\t\t\tnewAPIError = billingErr\n\t\t\tadmissionPreparationFailed = true\n\t\t\treturn\n')
    body_tail = "\n\t\t}\n\t\tc.Request.Body = io.NopCloser(bodyStorage)\n\n\t\t// The request plugins' reply checks"
    replace(relay, '\t\t\tbreak'+body_tail, '\t\t\tadmissionPreparationFailed = true\n\t\t\treturn'+body_tail)
    replace(relay, '\t\tfinishReply()\n', '\t\tfinishReply()\n\t\t}()\n\t\tif admissionPreparationFailed { break }\n')
    # The website supplies the UI. This internal gateway build exposes only its APIs.
    dist = source / 'web/dist'
    dist.mkdir(exist_ok=True)
    (dist / 'index.html').write_text('<!doctype html><title>Internal API gateway</title>')
    fmt = args.go.resolve().with_name('gofmt')
    subprocess.run([str(fmt), '-w', str(source/'controller/milvlg_admission.go'),
                    str(source/'controller/milvlg_cost_bridge.go'), str(source/'pkg/milvlgbridge'),
                    str(source/'middleware/request-id.go'), str(price),
                    str(source/'pkg/milvlgadmission'), str(source/'model/milvlg_routing.go'),
                    str(source/'model/milvlg_routing_test.go'), str(source/'service/milvlg_routing.go'),
                    str(source/'service/milvlg_routing_test.go'), str(relay), str(source/'main.go'),
                    str(source/'router/api-router.go')], check=True)
    env = {**os.environ, 'GOTOOLCHAIN':'local', 'GOCACHE':'/private/tmp/mailapi-go-cache',
           'GOMODCACHE':os.environ.get('GOMODCACHE','/private/tmp/mailapi-go-modules'), 'GOPATH':'/private/tmp/mailapi-go-path'}
    subprocess.run([str(args.go.resolve()), 'test', '-race', './pkg/milvlgadmission'], cwd=source, env=env, check=True)
    subprocess.run([str(args.go.resolve()), 'test', '-race', './pkg/milvlgbridge'], cwd=source, env=env, check=True)
    subprocess.run([str(args.go.resolve()), 'test', '-race', './middleware', '-run', '^TestMilvlgBridge'], cwd=source, env=env, check=True)
    subprocess.run([str(args.go.resolve()), 'test', '-race', './model', './service', '-run', '^TestMilvlg'], cwd=source, env=env, check=True)
    output = work / 'new-api-admission'
    subprocess.run([str(args.go.resolve()), 'build', '-o', str(output), '-ldflags',
                    '-X github.com/QuantumNous/new-api/common.Version=v1.0.0-rc.51-milvlg-admission.3', '.'], cwd=source, env=env, check=True)
    metadata = {'upstream_commit':COMMIT, 'upstream_archive_sha256':ARCHIVE_SHA256,
                'binary_sha256':hashlib.sha256(output.read_bytes()).hexdigest()}
    (work/'build.json').write_text(json.dumps(metadata, indent=2)+'\n')
    print(json.dumps(metadata))


if __name__ == '__main__':
    main()
