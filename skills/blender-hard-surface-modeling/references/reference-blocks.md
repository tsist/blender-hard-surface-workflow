# 从参考图调整有孔板

在 Windows PowerShell 7 里，从 [blenderctl 合成示例](https://github.com/tsist/blenderctl/tree/main/examples/reference_fit) 跑到保存并重开基版，保留同一终端中的 `$r`、`$built` 和 `Invoke-PlateExample`。先看训练图、留出误差和 `plan.json`。这个样件有独立标尺，正面 Y = 0，后面 Y = 20 mm。普通照片缺标定时只能估读投影比例，不能把隐藏的厚度当作已知值。

## 读清参数和配合

`reference.plan/1` 的 `asset` 和 `frozen` 绑定对象版本及冻结报告。`controls` 中的 `{"estimate":"width"}` 只接受可独立求解且可用的公制结果。另给毫米值时写明依据，例如 `{"mm":24,"basis":"design","source":"proposed clearance"}`。`known`、`estimate` 和 `design` 分别表示已知、估读和设计假设。照片比例 `ratio` 只支持后两类。

`recipe.parts` 按顺序给出唯一件名、`CUBE` 或 `CYLINDER`、本地三向毫米尺寸 `size`、世界毫米坐标 `center` 和轴向 `axis`。数字为毫米，字符串引用控制名，字典为线性组合，`$` 表示常量。`positive` 约束孔径小于板宽和板高。`cut` 只能引用先前声明的独立切刀。这里切刀沿 Y，深度比板厚多 2 mm，前后各穿出 1 mm。另加正值 `bevel` 时会生成加权法线步骤，需要 [0.3.8 配套运行包](https://github.com/tsist/blenderctl/blob/main/docs/HARD_SURFACE.md)。

## 改孔径并保留原件

只从未修改的基版发起改型。核对原作业回执、工程摘要和输入请求。改型由清单驱动，Blender 内保留网格和修改器，没有实时联动面板。

```powershell
$base = $built.data
$receipt = Join-Path $built.artifacts.job_directory 'result.json'
$edit = Get-Content -Raw "$r/plan.json" | ConvertFrom-Json -AsHashtable
$edit.base = @{
    candidate = @{file=$base.candidate; expected_sha256=$base.candidate_sha256}
    receipt = @{file=$receipt; expected_sha256=(Get-FileHash -LiteralPath $receipt).Hash.ToLowerInvariant()}
}
$edit.change = @{diameter=32}
$next = Join-Path $r ('change-' + [guid]::NewGuid().ToString('N') + '.json')
$edit | ConvertTo-Json -Depth 36 | Set-Content -LiteralPath $next -Encoding utf8
$delta = (Invoke-PlateExample model reference-plan --manifest $next).data
Get-Content -Raw $delta.manifest.file
```

清单应只临时显示 `Bore tool`，把其本地 X、Y 尺寸改为 0.032 m，再隐藏。若牵连 `Body`、遇到共享网格或出现手调差异，先保留当前状态并重新核对，禁止改摘要强行回放。

```powershell
if ((Get-FileHash -LiteralPath $delta.manifest.file).Hash -ne $delta.manifest.expected_sha256) { throw 'Manifest changed' }
$revised = Invoke-PlateExample model prepare --manifest $delta.manifest.file --file $delta.source.file --expected-sha256 $delta.source.expected_sha256
if (!$revised.data.source_unchanged -or $revised.data.reopen -ne 'pass') { throw 'Check source and candidate' }
$cold = Invoke-PlateExample scene inspect $revised.data.candidate --expected-sha256 $revised.data.candidate_sha256
$cold.data.objects | Select-Object name, hide_viewport
$base.candidate
$revised.data.candidate
```

在同一正视和斜后视下比较两个独立工程。孔径由 24 调至 32 mm，板外缘、中心和厚度应保持不变。绕到背面确认真正贯穿，检查布尔、隐藏切刀和孔壁。这个例子只验起形与改型，仍需按成品要求处理孔口和高光。
