import SwiftUI

struct SettingsView: View {
    @EnvironmentObject private var appState: AppState
    @StateObject private var vm = SettingsViewModel()

    @State private var showAddAlertSheet: Bool = false
    @State private var alertStockId: String = "2330"
    @State private var alertStockName: String = "台積電"
    @State private var alertType: String = "price_above"
    @State private var alertThresholdText: String = "1120"

    @State private var showAddBrokerSheet: Bool = false
    @State private var brokerCode: String = ""
    @State private var brokerName: String = ""
    @State private var brokerNote: String = ""

    var body: some View {
        NavigationStack {
            Form {
                // Freemium 訂閱與 Feature Flag 控制
                Section("會員方案與權限（Freemium Feature Flag）") {
                    Toggle(isOn: Binding(
                        get: { appState.featureFlags.isVIP },
                        set: { appState.setVIP($0) }
                    )) {
                        VStack(alignment: .leading, spacing: 2) {
                            Label("啟用 VIP 訂閱權限", systemImage: "crown.fill")
                                .foregroundColor(StockTheme.accentGold)
                            Text(appState.featureFlags.isVIP ? "無廣告、無限自選群組、完整歷史回溯與進階策略" : "免費版：2 組自選群組、近 26 週集保回溯")
                                .font(.caption2)
                                .foregroundColor(.secondary)
                        }
                    }
                }

                // 週更與盤後推播開關（APNs）
                Section("APNs 推播通知開關") {
                    Toggle("每週五集保大股東更新推播", isOn: $appState.weeklyTDCCPushEnabled)
                    Toggle("每日盤後三大法人異動推播", isOn: $appState.dailyInstPushEnabled)
                    Toggle("自選股到價警示推播", isOn: $appState.priceAlertPushEnabled)
                    Button("授權並向後端註冊 APNs 推播") {
                        Task {
                            _ = await PushNotificationService.shared.requestAuthorizationAndRegister()
                            await PushNotificationService.shared.syncTokenWithBackend(
                                PushNotificationService.shared.lastRegisteredToken ?? "simulator-demo-token",
                                weeklyTDCC: appState.weeklyTDCCPushEnabled,
                                dailyInst: appState.dailyInstPushEnabled,
                                priceAlert: appState.priceAlertPushEnabled
                            )
                            vm.statusMessage = "已同步推播偏好設定"
                        }
                    }
                }

                // 到價與大戶異動通知門檻
                Section {
                    ForEach(vm.alerts) { rule in
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(rule.stockName) (\(rule.stockId))")
                                    .font(.subheadline.bold())
                                Text("\(rule.typeDisplay) \(String(format: "%.2f", rule.thresholdValue))")
                                    .font(.caption)
                                    .foregroundColor(.secondary)
                            }
                            Spacer()
                            Image(systemName: rule.isEnabled ? "bell.fill" : "bell.slash")
                                .foregroundColor(StockTheme.accentGold)
                        }
                    }
                    .onDelete { offsets in
                        for idx in offsets {
                            let target = vm.alerts[idx]
                            Task { await vm.deleteAlert(target) }
                        }
                    }
                    Button {
                        showAddAlertSheet = true
                    } label: {
                        Label("新增到價／大戶通知門檻", systemImage: "plus.circle")
                    }
                } header: {
                    Text("到價與籌碼通知規則（\(vm.alerts.count)）")
                }

                // 自訂追蹤券商分點
                Section {
                    ForEach(vm.trackedBrokers) { b in
                        VStack(alignment: .leading, spacing: 2) {
                            HStack {
                                Text(b.brokerName).font(.subheadline.bold())
                                Text("(\(b.brokerCode))").font(.caption).foregroundColor(.secondary)
                            }
                            if !b.note.isEmpty {
                                Text(b.note).font(.caption2).foregroundColor(.secondary)
                            }
                        }
                    }
                    .onDelete { offsets in
                        for idx in offsets {
                            let target = vm.trackedBrokers[idx]
                            Task { await vm.removeBroker(target) }
                        }
                    }
                    Button {
                        showAddBrokerSheet = true
                    } label: {
                        Label("新增追蹤券商分點", systemImage: "plus.circle")
                    }
                } header: {
                    Text("自訂追蹤券商分點（\(vm.trackedBrokers.count)）")
                }

                // 連線與外觀設定
                Section("外觀與後端 API 連線") {
                    Toggle("深色模式", isOn: Binding(
                        get: { appState.preferredColorScheme == .dark },
                        set: { appState.preferredColorScheme = $0 ? .dark : .light }
                    ))
                    Toggle("強制離線模擬模式（Mock）", isOn: $appState.useOfflineMock)
                        .onChange(of: appState.useOfflineMock) { val in
                            APIClient.shared.configure(baseURL: appState.apiBaseURL, useOfflineMock: val)
                        }
                    TextField("後端 API URL", text: $appState.apiBaseURL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .onSubmit {
                            APIClient.shared.configure(baseURL: appState.apiBaseURL, useOfflineMock: appState.useOfflineMock)
                        }
                }

                if let msg = vm.statusMessage {
                    Section {
                        Text(msg).font(.caption).foregroundColor(.green)
                    }
                }
            }
            .navigationTitle("設定與通知")
            .navigationBarTitleDisplayMode(.inline)
            .task {
                await vm.loadAll()
            }
            .sheet(isPresented: $showAddAlertSheet) {
                NavigationStack {
                    Form {
                        TextField("股票代碼（如 2330）", text: $alertStockId)
                        TextField("股票名稱（選填）", text: $alertStockName)
                        Picker("通知類型", selection: $alertType) {
                            Text("股價突破").tag("price_above")
                            Text("股價跌破").tag("price_below")
                            Text("大戶單週增持%").tag("major_chip_jump")
                        }
                        TextField("觸發門檻數值", text: $alertThresholdText)
                            .keyboardType(.decimalPad)
                    }
                    .navigationTitle("新增通知規則")
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("取消") { showAddAlertSheet = false }
                        }
                        ToolbarItem(placement: .confirmationAction) {
                            Button("儲存") {
                                if let val = Double(alertThresholdText) {
                                    Task {
                                        await vm.createAlert(
                                            stockId: alertStockId,
                                            stockName: alertStockName,
                                            alertType: alertType,
                                            threshold: val
                                        )
                                        showAddAlertSheet = false
                                    }
                                }
                            }
                        }
                    }
                }
                .presentationDetents([.medium])
            }
            .sheet(isPresented: $showAddBrokerSheet) {
                NavigationStack {
                    Form {
                        TextField("分點代號（如 9268）", text: $brokerCode)
                        TextField("分點名稱（如 凱基-台北）", text: $brokerName)
                        TextField("備註（如 外資主力）", text: $brokerNote)
                    }
                    .navigationTitle("新增追蹤分點")
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("取消") { showAddBrokerSheet = false }
                        }
                        ToolbarItem(placement: .confirmationAction) {
                            Button("儲存") {
                                guard !brokerCode.isEmpty, !brokerName.isEmpty else { return }
                                Task {
                                    await vm.addBroker(code: brokerCode, name: brokerName, note: brokerNote)
                                    brokerCode = ""
                                    brokerName = ""
                                    brokerNote = ""
                                    showAddBrokerSheet = false
                                }
                            }
                        }
                    }
                }
                .presentationDetents([.medium])
            }
        }
    }
}
