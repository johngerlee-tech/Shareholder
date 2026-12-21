import SwiftUI

/// 籌碼排行／大盤（三層架構）：
/// 上層｜大盤資訊總覽 -> 中層｜Sticky 雙層切換列 + 基準日標註 -> 下層｜40% / 25% / 35% 排行清單
struct RankingView: View {
    @EnvironmentObject private var appState: AppState
    @StateObject private var vm = RankingViewModel()

    @State private var showMarketDetail: Bool = false
    @State private var quickAlertItem: RankingItem?
    @State private var quickAlertPriceText: String = ""
    @State private var toastMessage: String?

    var body: some View {
        NavigationStack {
            ScrollView {
                LazyVStack(spacing: 0, pinnedViews: [.sectionHeaders]) {
                    // 上層｜大盤資訊總覽
                    if let overview = vm.marketOverview {
                        marketOverviewHeader(overview)
                            .padding(.horizontal)
                            .padding(.vertical, 10)
                    }

                    // 中層（Sticky Header）＋ 下層（排行清單）
                    Section {
                        rankingListContent
                    } header: {
                        stickyFilterHeader
                    }
                }
            }
            .refreshable {
                await vm.loadAll()
            }
            .navigationTitle("籌碼追追追")
            .navigationBarTitleDisplayMode(.inline)
            .overlay(alignment: .bottom) {
                if let toast = toastMessage {
                    Text(toast)
                        .font(.caption.bold())
                        .padding(.horizontal, 14)
                        .padding(.vertical, 8)
                        .background(.ultraThinMaterial)
                        .clipShape(Capsule())
                        .padding(.bottom, 12)
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                }
            }
            .task {
                await vm.loadAll()
            }
            .sheet(isPresented: $showMarketDetail) {
                if let overview = vm.marketOverview {
                    MarketDetailSheet(overview: overview)
                }
            }
            .alert("快速設定到價通知", isPresented: Binding(
                get: { quickAlertItem != nil },
                set: { if !$0 { quickAlertItem = nil } }
            )) {
                TextField("目標價格", text: $quickAlertPriceText)
                    .keyboardType(.decimalPad)
                Button("儲存") {
                    if let item = quickAlertItem, let price = Double(quickAlertPriceText) {
                        let type = price >= item.price ? "price_above" : "price_below"
                        Task {
                            _ = await APIClient.shared.createAlert(
                                stockId: item.stockId,
                                stockName: item.name,
                                alertType: type,
                                threshold: price
                            )
                            showToast("已設定 \(item.name) 到價通知 \(String(format: "%.1f", price))")
                        }
                    }
                    quickAlertItem = nil
                }
                Button("取消", role: .cancel) { quickAlertItem = nil }
            } message: {
                if let item = quickAlertItem {
                    Text("\(item.name)(\(item.stockId)) 最新收盤價 \(String(format: "%.2f", item.price))")
                }
            }
        }
    }

    // MARK: - 上層｜大盤資訊總覽

    private func marketOverviewHeader(_ o: MarketOverview) -> some View {
        VStack(spacing: 10) {
            HStack(spacing: 10) {
                indexCard(
                    title: "加權指數",
                    close: o.taiexClose,
                    change: o.taiexChange,
                    pct: o.taiexChangePct,
                    vol: String(format: "量 %.0f 億", o.taiexVolumeBillion)
                )
                indexCard(
                    title: "櫃買指數",
                    close: o.tpexClose,
                    change: o.tpexChange,
                    pct: o.tpexChangePct,
                    vol: String(format: "量 %.0f 億", o.tpexVolumeBillion)
                )
            }

            VStack(spacing: 10) {
                RatioBarView(
                    advancing: o.advancingCount,
                    unchanged: o.unchangedCount,
                    declining: o.decliningCount
                )

                Divider()

                // 三大法人 + 融資融券 + 台指期外資 + 小台散戶多空比
                LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 3), spacing: 8) {
                    overviewStat("三大法人", StockTheme.formatSigned(o.totalInstBillion, decimals: 1, suffix: "億"), o.totalInstBillion)
                    overviewStat("外資買賣超", StockTheme.formatSigned(o.foreignNetBillion, decimals: 1, suffix: "億"), o.foreignNetBillion)
                    overviewStat("投信買賣超", StockTheme.formatSigned(o.trustNetBillion, decimals: 1, suffix: "億"), o.trustNetBillion)
                    overviewStat("融資增減", StockTheme.formatSigned(o.marginChangeBillion, decimals: 1, suffix: "億"), o.marginChangeBillion)
                    overviewStat("外資台指期", "\(o.txForeignOiNet)口", Double(o.txForeignOiNet))
                    overviewStat("小台多空比", StockTheme.formatSigned(o.mtxRetailRatioPct, decimals: 1, suffix: "%"), o.mtxRetailRatioPct)
                }

                HStack {
                    Text("點擊查看大盤籌碼完整詳情")
                        .font(.caption2)
                        .foregroundColor(.secondary)
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.caption2)
                        .foregroundColor(.secondary)
                }
            }
            .padding(12)
            .background(StockTheme.cardBackground)
            .clipShape(RoundedRectangle(cornerRadius: 12))
        }
        .contentShape(Rectangle())
        .onTapGesture {
            showMarketDetail = true
        }
    }

    private func indexCard(title: String, close: Double, change: Double, pct: Double, vol: String) -> some View {
        let col = StockTheme.color(for: change)
        return VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(title).font(.caption.bold()).foregroundColor(.secondary)
                Spacer()
                Text(vol).font(.caption2.monospacedDigit()).foregroundColor(.secondary)
            }
            Text(String(format: "%.2f", close))
                .font(.title3.bold().monospacedDigit())
                .foregroundColor(col)
            Text("\(StockTheme.formatSigned(change)) (\(StockTheme.formatSigned(pct, suffix: "%")))")
                .font(.caption.monospacedDigit())
                .foregroundColor(col)
        }
        .padding(11)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(StockTheme.cardBackground)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private func overviewStat(_ title: String, _ val: String, _ sign: Double) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.caption2).foregroundColor(.secondary)
            Text(val)
                .font(.caption.bold().monospacedDigit())
                .foregroundColor(StockTheme.color(for: sign))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - 中層｜Sticky 雙層切換列 + 基準日標註

    private var stickyFilterHeader: some View {
        VStack(spacing: 8) {
            // 第一層：市場範圍（全部／上市／上櫃／興櫃）
            HStack(spacing: 6) {
                ForEach(MarketScope.allCases) { scope in
                    Button {
                        vm.selectedMarket = scope
                        Task { await vm.reloadRankingsOnly() }
                    } label: {
                        Text(scope.title)
                            .font(.caption.weight(vm.selectedMarket == scope ? .bold : .regular))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 6)
                            .background(vm.selectedMarket == scope ? StockTheme.accentGold.opacity(0.22) : StockTheme.cardBackground)
                            .foregroundColor(vm.selectedMarket == scope ? StockTheme.accentGold : .primary)
                            .clipShape(RoundedRectangle(cornerRadius: 8))
                    }
                }
            }

            // 第二層：排行維度（集保大股東週更、法人籌碼日更 1/5/20 日、行情熱度、警示特殊）
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(RankingDimension.allCases) { dim in
                        Button {
                            vm.selectedDimension = dim
                            Task { await vm.reloadRankingsOnly() }
                        } label: {
                            HStack(spacing: 4) {
                                Text(dim.title)
                                Text(dim.badgeText)
                                    .font(.system(size: 9, weight: .bold))
                                    .padding(.horizontal, 4)
                                    .padding(.vertical, 1)
                                    .background(dim == .tdccMajor ? Color.orange.opacity(0.25) : Color.blue.opacity(0.25))
                                    .clipShape(Capsule())
                            }
                            .font(.caption.weight(vm.selectedDimension == dim ? .bold : .regular))
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(vm.selectedDimension == dim ? Color.accentColor.opacity(0.2) : StockTheme.cardBackground)
                            .clipShape(Capsule())
                        }
                    }
                }
            }

            // 動態副選項列：資料日期標註（區分週更 vs 日更）＋ 法人天期 ＋ 升降冪 ＋ 過濾低量
            HStack(spacing: 8) {
                Text(vm.rankingResponse?.dateLabel ?? "載入基準日中...")
                    .font(.caption2.monospacedDigit())
                    .foregroundColor(vm.selectedDimension == .tdccMajor ? .orange : .cyan)

                Spacer()

                if vm.selectedDimension.supportsPeriodDays {
                    Menu {
                        ForEach([1, 3, 5, 10, 20], id: \.self) { d in
                            Button("\(d) 日合計") {
                                vm.periodDays = d
                                Task { await vm.reloadRankingsOnly() }
                            }
                        }
                    } label: {
                        Label("\(vm.periodDays)日", systemImage: "calendar")
                            .font(.caption2.bold())
                    }
                }

                Button {
                    vm.excludeLowVolume.toggle()
                    Task { await vm.reloadRankingsOnly() }
                } label: {
                    Text(vm.excludeLowVolume ? "已濾低量" : "含低量")
                        .font(.caption2)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 3)
                        .background(vm.excludeLowVolume ? Color.green.opacity(0.2) : Color.gray.opacity(0.2))
                        .clipShape(Capsule())
                }

                Button {
                    vm.sortAscending.toggle()
                    Task { await vm.reloadRankingsOnly() }
                } label: {
                    Image(systemName: vm.sortAscending ? "arrow.up" : "arrow.down")
                        .font(.caption2.bold())
                        .padding(5)
                        .background(StockTheme.cardBackground)
                        .clipShape(Circle())
                }
            }

            // 40% / 25% / 35% 表頭欄位
            GeometryReader { geo in
                HStack(spacing: 0) {
                    Text("名次 / 個股")
                        .frame(width: geo.size.width * 0.40, alignment: .leading)
                    Text("股價 / 漲跌")
                        .frame(width: geo.size.width * 0.25, alignment: .trailing)
                    Text("主次籌碼指標")
                        .frame(width: geo.size.width * 0.35, alignment: .trailing)
                }
                .font(.caption2)
                .foregroundColor(.secondary)
            }
            .frame(height: 16)
        }
        .padding(.horizontal)
        .padding(.vertical, 8)
        .background(.regularMaterial)
    }

    // MARK: - 下層｜排行清單（40% / 25% / 35%）

    private var rankingListContent: some View {
        let items = vm.rankingResponse?.items ?? []
        return LazyVStack(spacing: 0) {
            ForEach(items) { item in
                rankingRow(item)
                    .contentShape(Rectangle())
                    .onTapGesture {
                        let target: StockDetailSection = item.targetTab == "technical" ? .technical : .chips
                        appState.openStock(item.stockId, section: target)
                    }
                    .contextMenu {
                        Button {
                            appState.toggleWatch(item.stockId)
                            showToast(appState.isWatched(item.stockId) ? "已加入自選：\(item.name)" : "已移出自選：\(item.name)")
                        } label: {
                            Label(appState.isWatched(item.stockId) ? "移出自選股" : "加入自選股", systemImage: "star")
                        }
                        Button {
                            quickAlertItem = item
                            quickAlertPriceText = String(format: "%.1f", item.price * 1.03)
                        } label: {
                            Label("設定到價通知", systemImage: "bell.badge")
                        }
                    }
                Divider().padding(.leading)
            }
        }
    }

    private func rankingRow(_ item: RankingItem) -> some View {
        let priceCol = StockTheme.color(for: item.change)
        let primaryCol = StockTheme.color(for: item.primaryValue)

        return GeometryReader { geo in
            HStack(spacing: 0) {
                // 左側 40%：名次 / 名稱 / 代號 / 市場標籤
                HStack(spacing: 8) {
                    Text("\(item.rank)")
                        .font(.caption.bold().monospacedDigit())
                        .frame(width: 22)
                        .foregroundColor(item.rank <= 3 ? StockTheme.accentGold : .secondary)

                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 4) {
                            Text(item.name)
                                .font(.subheadline.bold())
                                .lineLimit(1)
                            if appState.isWatched(item.stockId) {
                                Image(systemName: "star.fill")
                                    .font(.system(size: 9))
                                    .foregroundColor(StockTheme.accentGold)
                            }
                        }
                        HStack(spacing: 4) {
                            Text(item.stockId)
                                .font(.caption2.monospacedDigit())
                                .foregroundColor(.secondary)
                            MarketBadge(market: item.market)
                            if item.isDisposition {
                                Text("處").font(.system(size: 9, weight: .bold)).foregroundColor(.red)
                            } else if item.isAttention {
                                Text("注").font(.system(size: 9, weight: .bold)).foregroundColor(.orange)
                            }
                        }
                    }
                }
                .frame(width: geo.size.width * 0.40, alignment: .leading)

                // 中間 25%：股價 / 漲跌幅
                VStack(alignment: .trailing, spacing: 2) {
                    Text(String(format: "%.2f", item.price))
                        .font(.subheadline.bold().monospacedDigit())
                        .foregroundColor(priceCol)
                    Text(StockTheme.formatSigned(item.changePct, suffix: "%"))
                        .font(.caption2.monospacedDigit())
                        .foregroundColor(priceCol)
                }
                .frame(width: geo.size.width * 0.25, alignment: .trailing)

                // 右側 35%：動態主次籌碼數值 + 快捷星號
                HStack(spacing: 6) {
                    VStack(alignment: .trailing, spacing: 2) {
                        Text(item.primaryDisplay)
                            .font(.subheadline.bold().monospacedDigit())
                            .foregroundColor(vm.selectedDimension == .alertSpecial ? .orange : primaryCol)
                        Text("\(item.secondaryLabel) \(item.secondaryDisplay)")
                            .font(.caption2.monospacedDigit())
                            .foregroundColor(.secondary)
                    }
                    Button {
                        appState.toggleWatch(item.stockId)
                        showToast(appState.isWatched(item.stockId) ? "已加入自選：\(item.name)" : "已移出自選：\(item.name)")
                    } label: {
                        Image(systemName: appState.isWatched(item.stockId) ? "star.fill" : "plus.circle")
                            .font(.caption)
                            .foregroundColor(appState.isWatched(item.stockId) ? StockTheme.accentGold : .secondary)
                    }
                    .buttonStyle(.plain)
                }
                .frame(width: geo.size.width * 0.35, alignment: .trailing)
            }
            .padding(.horizontal)
        }
        .frame(height: 58)
    }

    private func showToast(_ msg: String) {
        withAnimation { toastMessage = msg }
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) {
            withAnimation { toastMessage = nil }
        }
    }
}
