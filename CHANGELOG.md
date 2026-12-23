# 更新日志

## 1.0.11

- 补齐三种语言的本机连接、单臂与双臂实测读数、采样与发送时间、精细键和离合。C++17 统一使用 `omnilink::Device`，移除旧的 C++ `Client`。包含 `<omnilink/device.hpp>` 并链接 `omnilink::device`。
- 采集时复用已校验的双帧解码结果，保留原始帧读取方式。
- 新增保存精细速率的接口，Python 为 `set_fine_rate()`，C 和 C++ 同步提供。左右臂、胸屏、Studio 和 SDK 共用同一个值，重启后保留。升级后请重启采集服务。
- 精细模式默认使用设备上的速率，不再固定为 1/3。需要固定倍率时传入 `target`。
- 修正精细模式的 J2 默认行程，左臂为 −40° 至 +215°，右臂为 −215° 至 +40°。

English

- Adds local device selection, measured single and dual-arm feedback, explicit sample and send times, and momentary controls across Python, C and C++. The C++17 API now has one entry point, omnilink::Device. The previous C++ Client is removed. Include <omnilink/device.hpp> and link omnilink::device.
- Reuses validated paired frames during acquisition while preserving raw frame access.
- Adds `set_fine_rate()` in Python, C and C++ to save the precision rate on the controller. Both arms, the chest display, Studio and the SDK share one value that survives a restart. Restart the collector after updating.
- Precision mode follows the rate stored on the device instead of a fixed 1/3. Pass `target` to use a fixed rate.
- Corrects the default J2 travel in precision mode to −40° to +215° on the left arm and −215° to +40° on the right arm.

## 1.0.10

- 支持控制器 1.0.8 的精细速率和双臂离合。旧版双档接口已移除，请同步更新固件并重启采集服务。
- Python 新增精细模式和按住离合接口。松开离合后从新位置继续，停手时保持虚拟关节角。
- 直接使用精细模式时可指定主臂模型，分别限制末端位置和朝向偏差。

English

- Supports the single precision rate and dual-arm clutch in controller firmware 1.0.8. The two-preset API has been removed. Update the controller and restart the collector.
- Python adds momentary precision and clutch controls. Release the clutch to continue from the new hand position. The virtual pose stays fixed when the arm is still.
- Supply a leader model to FineMode to set separate position and orientation limits at the end effector.

## 1.0.9

- Python、C 和 C++ 支持读取单臂或双臂缩放后的关节角度、对齐主臂姿态，以及查询倍率和离合状态。
- LeRobot 可将缩放后的输出传给现有逆解。对齐会改变目标角度，请先暂停跟随并释放离合。
- 网页工作台已独立，SDK 安装包只保留设备服务、开发接口和运动学模型。升级后请重启采集服务。

English

- Read scaled joint angles for one or both arms, align output to the leader pose, and check the scale and clutch state in Python, C and C++.
- LeRobot can pass scaled angles to your existing IK solver. Alignment changes the target angles. Pause following and release the clutch first.
- The web app is now separate. The SDK includes the device service, APIs and kinematic model. Restart the collector after updating.

## 1.0.8

- 修复关节角度跨过 ±180° 时，工作台读数和曲线跳变的问题。

## 1.0.7

- SDK 与 OmniLink Lite 模型采用 BSD-3-Clause 许可证，工作台导出的 URDF 压缩包附带许可全文。

- Python 可以用 `Device.open()` 自动发现本机采集服务，与工作台共享设备连接。新增 Python 首次读数示例和独立 USB 协议示例。
- 在「设备升级」中可以选择本地 URDF 模型包或本机 SDK 安装包。运行日志按「SDK」和「设备端」区分来源，并显示简短原因。
- 工作台三维姿态以 60 Hz 为绘制目标，使用短时关节插补。
- 手机上打开运行日志时隐藏姿态同步行。「导出」和「清空」按钮统一尺寸。
- 设备连接页已移除「SDK 与模型更新」，可在工作台的「设备升级」中检查更新。
- 可在工作台下载包含网格文件的 URDF 模型包。版本一致时直接使用本机文件。
- 设备概况显示实际连接方式和设备 IP，网络状态自动刷新。通过串口可点击「更改 Wi-Fi 网络」选择网络，或切换到无线连接。
- 运行日志中的事件码使用正文颜色。
- 工作台更新页提供控制器、URDF 和 SDK 更新。
- 顶栏按钮改为「运行日志」，按钮旁的记录数已移除。

## 1.0.6

- 在工作台点击检查更新即可查看最新版本。

## 1.0.5

- 在顶栏点击「错误日志」即可打开或收起日志，并查看最近记录数。
- 编码器逐轴检查。只要有一个需要更新，就能开始升级；其余已是最新或更高版本的编码器会自动跳过。

## 1.0.4

- 无法识别已连接控制器的固件时，工作台只提示「当前固件不支持在线升级」。

## 1.0.3

- 在「设备连接」中选择 USB 或 Wi-Fi。在「设备概况」配好网络后，可以直接点「切换到 Wi-Fi」。
- 打开「设备概况」即可看到网络详情，移除了「反馈详情」。正式版移除了调试启动入口。
- 检查更新时，如果已经是最新版本，只显示「已是当前渠道最新版本」。
- 旧控制器已连接但无法匹配在线更新时，工作台会说明原因和下一步。

## 1.0.2

- 在工作台检查更新时，可以看到该版本新增或改进了什么。已安装最新版本时也能查看。

## 1.0.1

- 检查更新时，工作台会自动匹配控制器型号。选择本地固件时也会核对型号，避免装错。

## 1.0.0

- 工作台可分别检查和更新控制器、编码器、URDF 和 SDK。安装前可以看到当前版本、可用版本和下载大小。
- 编码器支持一次更新双臂全部 14 个关节，每个关节的更新结果都可以查看。
- 更新 URDF 后，工作台会加载新模型。更新 SDK 后，工作台会自动重新打开。

<!-- 后续每次有用户可见的改动，先记入“待发布”。打标签前移到对应版本，用用户能完成什么或改善了什么来描述。 -->
