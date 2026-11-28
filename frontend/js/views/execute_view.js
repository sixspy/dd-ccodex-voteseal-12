window.VSExecute = {
  data() {
    return { rows: [], err: "", form: { code: "", queue_id: 1, note: "" } };
  },
  async mounted(){ await this.load(); },
  methods: {
    async load(){ try{ this.rows = await VSApi.receipts(); this.err=""; } catch(e){ this.err=e.message; } },
    // 甲路径：空桩期写正式回执，后端 501 拒写（正式回执零增）
    async run(){ try{ await VSApi.execute(this.form); await this.load(); } catch(e){ this.err=e.message; } },
    // 乙路径：桥接意图只落影子草案，不冒充链上
    async draft(){ try{ await VSApi.shadowExecute(this.form); this.err=""; await this.load(); } catch(e){ this.err=e.message; } },
    // 桥通后升正
    async promote(id){ try{ await VSApi.promote(id); this.err=""; await this.load(); } catch(e){ this.err=e.message; } },
    tagClass(r){ return r.status==="official" && r.bridge_state==="ready" ? "tag ok" : "tag warn"; },
  },
  template: `
  <div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="panel">
      <h2>执行到期提案</h2>
      <div class="form-row">
        <div class="field"><label>回执号</label><input v-model="form.code" /></div>
        <div class="field"><label>时锁条目 ID（ready）</label><input type="number" v-model.number="form.queue_id" /></div>
      </div>
      <div class="form-row">
        <button class="btn" @click="run">写正式回执（空桩期 501 拒写）</button>
        <button class="btn ghost" @click="draft">只落影子草案（桥接意图）</button>
      </div>
    </div>
    <div class="panel">
      <h2>执行回执</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>回执</th><th>提案</th><th>队列</th><th>状态</th><th>桥接态</th><th>摘要</th><th>执行人</th><th></th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.id">
              <td>{{ r.code }}</td><td>{{ r.proposal_id }}</td><td>{{ r.queue_id }}</td>
              <td><span :class="tagClass(r)">{{ r.status }}</span></td>
              <td><span class="tag" :class="r.bridge_state==='ready'?'ok':'warn'">{{ r.bridge_state }}</span></td>
              <td>{{ r.tx_digest }}</td><td>{{ r.executed_by }}</td>
              <td><button class="btn ghost" v-if="r.status==='shadow'" @click="promote(r.queue_id)">桥通后升正</button></td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>`
};
