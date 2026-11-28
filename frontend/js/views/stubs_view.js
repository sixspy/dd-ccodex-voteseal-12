window.VSStubs = {
  data() { return { rows: [], err: "", msg: "" }; },
  async mounted(){ await this.load(); },
  methods: {
    async load(){ try{ this.rows = await VSApi.stubs(); this.err=""; } catch(e){ this.err=e.message; } },
    async hit(name){
      try {
        if (name==='l1_rpc') await VSApi.stubL1();
        else await VSApi.stubOracle();
        this.msg = "意外成功";
      } catch(e){ this.err = e.message; this.msg=""; }
    },
    async bridgeOn(){
      try { await VSApi.stubL1Ready("桥接通"); this.err=""; this.msg="l1_rpc 已升 ready，影子草案可升正"; await this.load(); }
      catch(e){ this.err = e.message; this.msg=""; }
    }
  },
  template: `
  <div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="msg ok" v-if="msg">{{ msg }}</div>
    <div class="panel">
      <h2>外部空桩</h2>
      <p class="msg">空桩期正式回执拒写；仅 l1_rpc 升 ready 后，影子回执草案方可升正。</p>
      <div class="table-wrap">
        <table>
          <thead><tr><th>名称</th><th>标题</th><th>状态</th><th>说明</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.name">
              <td>{{ r.name }}</td><td>{{ r.title }}</td>
              <td><span class="tag" :class="r.status==='ready'?'ok':'warn'">{{ r.status }}</span></td>
              <td>{{ r.note }}</td>
              <td>
                <button class="btn ghost" @click="hit(r.name)">试调（空桩期望 501）</button>
                <button class="btn" v-if="r.name==='l1_rpc' && r.status!=='ready'" @click="bridgeOn">桥接通（升 ready）</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>`
};
