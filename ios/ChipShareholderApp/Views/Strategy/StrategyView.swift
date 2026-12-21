import SwiftUI

struct StrategyView: View {
    @EnvironmentObject private var appState: AppState
    @StateObject private var vm = StrategyViewModel()
    @State private var showVIPPrompt: Bool = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    // 模式切換：精選複合模型 vs 自訂條件
                    Picker("選股模式", selection: $vm.customMode) {
                        Text("精選策略模型").tag(false)
                        Text("自訂複合條件").tag(true)
                    }
                    .pickerStyle(.segmented)
                    .padding(.horizontal)
                    .onChange(of: vm.customMode) { _ in
                        Task { await vm.runSelectedStrategy() }
                    }

                    if !vm.customMode {
                        // 精選策略卡片列
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 12) {
                                ForEach(vm.presets) { preset in
                                    strategyPresetCard(preset)
                                }
                            }
                            .padding(.horizontal)
                        }
                    } else {
                        customFilterPanel
                            .padding(.horizontal)
                    }

                    // 篩選結果標頭
                    HStack {
                        Text("符合條件標的（\(vm.screenResult?.totalMatched ?? 0) 檔）")
                            .font(.headline)
                        Spacer()
                        if let tdcc = vm.screenResult?.tdccDate {
                            Text("集保基準：\(tdcc)")
                                .font(.caption2.monospacedDigit())
                                .foregroundColor(.secondary)
                        }
                    }
                    .padding(.horizontal)

                    // 符合條件股票清單
                    if let items = vm.screenResult?.items, !items.isEmpty {
                        LazyVStack(spacing: 10) {
                            ForEach(items) { item in
                                matchedStockCard(item)
                                    .onTapGesture {
                                        appState.openStock(item.stockId, section: .chips)
                                    }
                            }
                        }
                        .padding(.horizontal)
                    } else {
                        Text("目前條件無符合個股，請放寬篩選門檻後重試")
                            .font(.subheadline)
                            .foregroundColor(.secondary)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 40)
                    }
                }
                .padding(.vertical, 10)
            }
            .navigationTitle("策略選股")
            .navigationBarTitleDisplayMode(.inline)
            .task {
                await vm.loadPresetsAndRun()
            }
            .alert("此為 VIP 進階複合策略", isPresented: $showVIPPrompt) {
                Button("前往設定體驗 VIP") { appState.selectedTab = .settings }
                Button("取消", role: .cancel) {}
            } message: {
                Text("開啟 VIP 訂閱即可解鎖主力融資同步與土洋法人共識策略選股。")
            }
        }
    }

    private func strategyPresetCard(_ preset: StrategyPreset) -> some View {
        let isSelected = vm.selectedPresetId == preset.id
        let isLocked = preset.isVipOnly && !appState.featureFlags.canAccessVIPStrategies

        return Button {
            if isLocked {
                showVIPPrompt = true
            } else {
                vm.selectedPresetId = preset.id
                Task { await vm.runSelectedStrategy() }
            }
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text(preset.subtitle)
                        .font(.caption2.bold())
                        .foregroundColor(StockTheme.accentGold)
                    Spacer()
                    if isLocked {
                        Image(systemName: "lock.fill")
                            .font(.caption)
                            .foregroundColor(StockTheme.accentGold)
                    } else {
                        Text("\(preset.matchCount) 檔")
                            .font(.caption2.bold().monospacedDigit())
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Color.accentColor.opacity(0.2))
                            .clipShape(Capsule())
                    }
                }
                Text(preset.name)
                    .font(.subheadline.bold())
                    .foregroundColor(.primary)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)

                Text(preset.description)
                    .font(.caption2)
                    .foregroundColor(.secondary)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)

                HStack(spacing: 4) {
                    ForEach(preset.tags, id: \.self) { tag in
                        Text(tag)
                            .font(.system(size: 10))
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Color.secondary.opacity(0.15))
                            .clipShape(Capsule())
                    }
                }
            }
            .padding(12)
            .frame(width: 245, alignment: .leading)
            .background(StockTheme.cardBackground)
            .overlay(
                RoundedRectangle(cornerRadius: 12)
                    .stroke(isSelected ? StockTheme.accentGold : Color.clear, lineWidth: 1.5)
            )
            .clipShape(RoundedRectangle(cornerRadius: 12))
            .opacity(isLocked ? 0.72 : 1.0)
        }
        .buttonStyle(.plain)
    }

    private var customFilterPanel: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("大股東張數門檻")
                Spacer()
                Picker("張數", selection: $vm.customRequest.majorThresholdLots) {
                    Text("400張").tag(400)
                    Text("600張").tag(600)
                    Text("1000張").tag(1000)
                }
                .pickerStyle(.segmented)
                .frame(width: 200)
            }
            Toggle("散戶（<10張）持股同步減少", isOn: $vm.customRequest.requireMinorDown)
            Toggle("內部人（董監）持股穩定", isOn: $vm.customRequest.requireInsiderStable)
            Stepper("外資投信連買天數 ≥ \(vm.customRequest.minForeignTrustBuyDays) 日", value: $vm.customRequest.minForeignTrustBuyDays, in: 0...5)
            Toggle("排除低流動性（<300張）", isOn: $vm.customRequest.excludeLowVolume)

            Button {
                Task { await vm.runSelectedStrategy() }
            } label: {
                Text("執行複合策略篩選")
                    .font(.subheadline.bold())
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 10)
                    .background(StockTheme.accentGold)
                    .foregroundColor(.black)
                    .clipShape(RoundedRectangle(cornerRadius: 10))
            }
        }
        .font(.subheadline)
        .padding(12)
        .background(StockTheme.cardBackground)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private func matchedStockCard(_ item: StrategyMatchedStock) -> some View {
        let priceCol = StockTheme.color(for: item.changePct)
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(item.name).font(.headline)
                        Text(item.stockId).font(.caption.monospacedDigit()).foregroundColor(.secondary)
                        MarketBadge(market: item.market)
                    }
                    Text(item.industry).font(.caption2).foregroundColor(.secondary)
                }
                Spacer()
                VStack(alignment: .trailing, spacing: 2) {
                    Text(String(format: "%.2f", item.price))
                        .font(.headline.monospacedDigit())
                        .foregroundColor(priceCol)
                    Text(StockTheme.formatSigned(item.changePct, suffix: "%"))
                        .font(.caption.monospacedDigit())
                        .foregroundColor(priceCol)
                }
            }

            HStack(spacing: 12) {
                Text("大戶 \(String(format: "%.1f%%", item.majorRatioPct)) (\(StockTheme.formatSigned(item.majorRatioWow, suffix: "%")))")
                    .font(.caption.bold().monospacedDigit())
                    .foregroundColor(StockTheme.color(for: item.majorRatioWow))
                Text("法人5日 \(item.inst5dNet >= 0 ? "+" : "")\(item.inst5dNet)張")
                    .font(.caption.monospacedDigit())
                    .foregroundColor(StockTheme.color(for: item.inst5dNet))
            }

            // 符合理由標籤
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(item.matchedReasons, id: \.self) { reason in
                        Text(reason)
                            .font(.caption2)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(StockTheme.accentGold.opacity(0.16))
                            .foregroundColor(StockTheme.accentGold)
                            .clipShape(Capsule())
                    }
                }
            }
        }
        .padding(12)
        .background(StockTheme.cardBackground)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }
}
