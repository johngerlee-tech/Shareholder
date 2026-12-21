import SwiftUI

struct WatchlistView: View {
    @EnvironmentObject private var appState: AppState
    @StateObject private var vm = WatchlistViewModel()

    @State private var selectedGroupIndex: Int = 0
    @State private var showAddGroupSheet: Bool = false
    @State private var newGroupName: String = ""
    @State private var newGroupCategory: String = "主題"
    @State private var showVIPLimitAlert: Bool = false
    @State private var editingThresholdStock: StockSummary?

    private let categories = ["主題", "產業", "波段策略", "持股狀態"]
    private let thresholdOptions = [400, 600, 800, 1000]

    private var activeGroup: WatchlistGroup? {
        guard !appState.watchlistGroups.isEmpty else { return nil }
        let idx = min(selectedGroupIndex, appState.watchlistGroups.count - 1)
        return appState.watchlistGroups[idx]
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                // 群組分類列
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(Array(appState.watchlistGroups.enumerated()), id: \.element.id) { idx, grp in
                            Button {
                                selectedGroupIndex = idx
                                reloadActiveGroup()
                            } label: {
                                HStack(spacing: 4) {
                                    Text(grp.name)
                                        .font(.subheadline.weight(idx == selectedGroupIndex ? .bold : .regular))
                                    Text("(\(grp.stockIds.count))")
                                        .font(.caption2)
                                }
                                .padding(.horizontal, 12)
                                .padding(.vertical, 7)
                                .background(
                                    idx == selectedGroupIndex
                                    ? StockTheme.accentGold.opacity(0.22)
                                    : StockTheme.cardBackground
                                )
                                .foregroundColor(idx == selectedGroupIndex ? StockTheme.accentGold : .primary)
                                .clipShape(Capsule())
                            }
                        }

                        Button {
                            showAddGroupSheet = true
                        } label: {
                            Label("新增群組", systemImage: "plus")
                                .font(.caption.bold())
                                .padding(.horizontal, 10)
                                .padding(.vertical, 7)
                                .background(StockTheme.cardBackground)
                                .clipShape(Capsule())
                        }
                    }
                    .padding(.horizontal)
                    .padding(.vertical, 10)
                }

                // 檢視欄位切換（籌碼視角 vs 基本面視角）
                HStack {
                    if let grp = activeGroup {
                        Text("分類：\(grp.category)")
                            .font(.caption)
                            .foregroundColor(.secondary)
                    }
                    Spacer()
                    Picker("欄位", selection: $vm.showFundamentals) {
                        Text("籌碼與走勢").tag(false)
                        Text("基本面指標").tag(true)
                    }
                    .pickerStyle(.segmented)
                    .frame(width: 210)
                }
                .padding(.horizontal)
                .padding(.bottom, 8)

                // 自選股清單
                if let grp = activeGroup, !grp.stockIds.isEmpty {
                    List {
                        ForEach(grp.stockIds, id: \.self) { sid in
                            if let stock = vm.stocksById[sid] {
                                watchlistRow(stock)
                                    .contentShape(Rectangle())
                                    .onTapGesture {
                                        appState.openStock(stock.stockId, section: .chips)
                                    }
                                    .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                                        Button("門檻") {
                                            editingThresholdStock = stock
                                        }
                                        .tint(.orange)

                                        Button(role: .destructive) {
                                            appState.toggleWatch(stock.stockId)
                                            reloadActiveGroup()
                                        } label: {
                                            Label("移除", systemImage: "trash")
                                        }
                                    }
                            }
                        }
                    }
                    .listStyle(.plain)
                    .refreshable {
                        await loadCurrent()
                    }
                } else {
                    VStack(spacing: 12) {
                        Image(systemName: "star.slash")
                            .font(.largeTitle)
                            .foregroundColor(.secondary)
                        Text("此群組尚無自選股")
                            .font(.headline)
                        Text("可從「籌碼排行」左滑或長按個股加入自選")
                            .font(.caption)
                            .foregroundColor(.secondary)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .navigationTitle("自選股")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .navigationBarTrailing) {
                    Button {
                        reloadActiveGroup()
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                }
            }
            .task {
                await loadCurrent()
            }
            .sheet(isPresented: $showAddGroupSheet) {
                NavigationStack {
                    Form {
                        Section("群組資訊") {
                            TextField("群組名稱（例：高股息存股）", text: $newGroupName)
                            Picker("群組分類", selection: $newGroupCategory) {
                                ForEach(categories, id: \.self) { Text($0).tag($0) }
                            }
                        }
                        Section {
                            Text("目前額度：\(appState.watchlistGroups.count) / \(appState.featureFlags.maxWatchlistGroups) 組")
                                .font(.caption)
                                .foregroundColor(.secondary)
                        }
                    }
                    .navigationTitle("新增自選群組")
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("取消") { showAddGroupSheet = false }
                        }
                        ToolbarItem(placement: .confirmationAction) {
                            Button("建立") {
                                let trimmed = newGroupName.trimmingCharacters(in: .whitespaces)
                                guard !trimmed.isEmpty else { return }
                                if appState.addWatchlistGroup(name: trimmed, category: newGroupCategory) {
                                    selectedGroupIndex = appState.watchlistGroups.count - 1
                                    newGroupName = ""
                                    showAddGroupSheet = false
                                } else {
                                    showAddGroupSheet = false
                                    showVIPLimitAlert = true
                                }
                            }
                        }
                    }
                }
                .presentationDetents([.medium])
            }
            .sheet(item: $editingThresholdStock) { stock in
                thresholdEditorSheet(for: stock)
            }
            .alert("已達免費版群組上限", isPresented: $showVIPLimitAlert) {
                Button("前往設定體驗 VIP") { appState.selectedTab = .settings }
                Button("取消", role: .cancel) {}
            } message: {
                Text("免費版最多建立 2 組自選股群組，升級 VIP 可享無限自訂群組與完整歷史籌碼。")
            }
        }
    }

    @ViewBuilder
    private func watchlistRow(_ stock: StockSummary) -> some View {
        let cfg = appState.threshold(for: stock.stockId)
        let priceColor = StockTheme.color(for: stock.change)

        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 8) {
                // 名稱與代碼
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 5) {
                        Text(stock.name)
                            .font(.headline)
                        MarketBadge(market: stock.market)
                    }
                    HStack(spacing: 6) {
                        Text(stock.stockId)
                            .font(.caption.monospacedDigit())
                            .foregroundColor(.secondary)
                        Button {
                            editingThresholdStock = stock
                        } label: {
                            Text(">\(cfg.majorLots)張")
                                .font(.caption2.bold())
                                .padding(.horizontal, 5)
                                .padding(.vertical, 1)
                                .background(StockTheme.accentGold.opacity(0.18))
                                .foregroundColor(StockTheme.accentGold)
                                .clipShape(RoundedRectangle(cornerRadius: 4))
                        }
                        .buttonStyle(.plain)
                    }
                }

                Spacer()

                if !vm.showFundamentals {
                    SparklineView(values: stock.sparkline, isUp: stock.change >= 0)
                }

                // 報價與漲跌幅
                VStack(alignment: .trailing, spacing: 2) {
                    Text(String(format: "%.2f", stock.price))
                        .font(.headline.monospacedDigit())
                        .foregroundColor(priceColor)
                    Text("\(StockTheme.formatSigned(stock.change)) (\(StockTheme.formatSigned(stock.changePct, suffix: "%")))")
                        .font(.caption2.monospacedDigit())
                        .foregroundColor(priceColor)
                }
                .frame(minWidth: 96, alignment: .trailing)
            }

            if !vm.showFundamentals {
                // 大股東 / 小股東持股比例與週增減
                if let chip = stock.chipSummary {
                    HStack(spacing: 12) {
                        chipStatPill(
                            title: "大戶(\(chip.majorThresholdLots)張)",
                            ratio: chip.majorRatioPct,
                            wow: chip.majorRatioWow
                        )
                        chipStatPill(
                            title: "散戶(<\(chip.minorThresholdLots)張)",
                            ratio: chip.minorRatioPct,
                            wow: chip.minorRatioWow
                        )
                    }
                }
            } else if let fund = stock.fundamental {
                // 基本面指標（營收、毛利率、營益率、淨利率、ROE、ROA）
                LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 3), spacing: 6) {
                    metricMini("單月營收", String(format: "%.0fM", fund.monthlyRevenueMillion))
                    metricMini("毛利率", String(format: "%.1f%%", fund.grossMarginPct))
                    metricMini("營益率", String(format: "%.1f%%", fund.operatingMarginPct))
                    metricMini("淨利率", String(format: "%.1f%%", fund.netMarginPct))
                    metricMini("ROE", String(format: "%.1f%%", fund.roePct))
                    metricMini("ROA", String(format: "%.1f%%", fund.roaPct))
                }
            }
        }
        .padding(.vertical, 4)
    }

    private func chipStatPill(title: String, ratio: Double, wow: Double) -> some View {
        HStack(spacing: 4) {
            Text(title)
                .font(.caption2)
                .foregroundColor(.secondary)
            Text(String(format: "%.1f%%", ratio))
                .font(.caption2.bold().monospacedDigit())
            Text(StockTheme.formatSigned(wow, suffix: "%"))
                .font(.caption2.bold().monospacedDigit())
                .foregroundColor(StockTheme.color(for: wow))
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 4)
        .background(StockTheme.cardBackground)
        .clipShape(RoundedRectangle(cornerRadius: 6))
    }

    private func metricMini(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.caption2)
                .foregroundColor(.secondary)
            Text(value)
                .font(.caption.bold().monospacedDigit())
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(6)
        .background(StockTheme.cardBackground)
        .clipShape(RoundedRectangle(cornerRadius: 6))
    }

    private func thresholdEditorSheet(for stock: StockSummary) -> some View {
        let current = appState.threshold(for: stock.stockId).majorLots
        return NavigationStack {
            VStack(alignment: .leading, spacing: 16) {
                Text("依股本大小自訂 \(stock.name)(\(stock.stockId)) 的大股東張數門檻（股本約 \(String(format: "%.1f", stock.capitalBillion)) 億）")
                    .font(.subheadline)
                    .foregroundColor(.secondary)

                ForEach(thresholdOptions, id: \.self) { lots in
                    Button {
                        appState.setThreshold(for: stock.stockId, majorLots: lots)
                        editingThresholdStock = nil
                        reloadActiveGroup()
                    } label: {
                        HStack {
                            Text("大於 \(lots) 張以上大戶")
                                .font(.headline)
                            Spacer()
                            if current == lots {
                                Image(systemName: "checkmark.circle.fill")
                                    .foregroundColor(StockTheme.accentGold)
                            }
                        }
                        .padding()
                        .background(StockTheme.cardBackground)
                        .clipShape(RoundedRectangle(cornerRadius: 10))
                    }
                    .buttonStyle(.plain)
                }
                Spacer()
            }
            .padding()
            .navigationTitle("大股東門檻設定")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("關閉") { editingThresholdStock = nil }
                }
            }
        }
        .presentationDetents([.medium])
    }

    private func reloadActiveGroup() {
        Task { await loadCurrent() }
    }

    private func loadCurrent() async {
        guard let grp = activeGroup else { return }
        await vm.loadStocks(for: grp.stockIds, thresholds: appState.stockThresholds)
    }
}
